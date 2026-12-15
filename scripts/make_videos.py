"""Build one short MP4 per feature into docs/videos/. Run: MUJOCO_GL=egl .venv/bin/python scripts/make_videos.py [feature ...]"""

from __future__ import annotations

import argparse
import json
import os

os.environ.setdefault("MUJOCO_GL", "egl")

import subprocess
import sys
import tempfile
import textwrap
from pathlib import Path

import imageio.v3 as iio
import numpy as np
from PIL import Image, ImageDraw, ImageFont

from robocoder.demo import write_demo_controller
from robocoder.heldout import heldout_seeds, overfit_arm_reach_source
from robocoder.episode import evaluate, report_markdown, safety_line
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


def card(title: str, lines: list[str], seconds: float, color=ACCENT, mono: bool = False, size: int = 18, title_size: int = 26) -> Frames:
    img = Image.new("RGB", (W, H), BG)
    d = ImageDraw.Draw(img)
    d.text((24, 20), title, fill=color, font=font(title_size))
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


T2_PARENT = "1213015^"  # last commit before the T2 grader audit changed biped_balance's rules


def _git_show(rev_path: str) -> str:
    return subprocess.run(["git", "show", rev_path], cwd=ROOT, capture_output=True, text=True, check=True).stdout


def task_versioning(work: Path) -> Frames:
    import io
    import types

    from robocoder.regrade import regrade_results
    from robocoder.types import AttemptRecord, RunResult

    task = get_task("biped_balance")
    rel = "robocoder/tasks/biped_balance"
    old_ctrl = write_controller(work, "old_biped_reference", _git_show(f"{T2_PARENT}:{rel}/reference_controller.py"))
    module = types.ModuleType("biped_balance_v1")
    module.__file__ = str(ROOT / rel / "task.py")  # old rules, same scene file
    exec(compile(_git_show(f"{T2_PARENT}:{rel}/task.py"), "biped_balance_v1/task.py", "exec"), module.__dict__)
    v1 = module.TASK
    old = evaluate(v1, old_ctrl, [0], work / "tv_v1", render=True)
    new = run(task.name, old_ctrl, work, "tv_v2", seeds=(0,))
    o, n = old.seeds[0], new.seeds[0]

    frames = card("Task versions + regrade", [
        "Every result now records which task rules graded it:",
        "  task_version  (bumped by hand when a check changes)",
        "  task_hash     (SHA-256 of whole task folder,",
        "                 minus reference_controller.py)",
        "",
        "Why: the grader audit (T2) tightened three tasks",
        "(cartpole_balance, pick_place, biped_balance -> v2).",
        "Old scores were graded under the old rules.",
    ], 4.5)
    frames += clip(gif_frames(o.gif), f"biped_balance v{v1.version} rules: " + ("PASS" if o.passed else f"FAIL {o.failure_reason}"),
                   GOOD if o.passed else BAD, dup=1)
    frames += clip(gif_frames(n.gif), f"Same controller, v{task.version} rules: " + ("PASS" if n.passed else f"FAIL {n.failure_reason}"),
                   GOOD if n.passed else BAD, dup=1)

    # A result saved before task versions existed (graded under v1 rules), then a real regrade over it.
    results = work / "results"
    (results / "controllers").mkdir(parents=True)
    code = old_ctrl.read_text()
    stem = "2026-12-13_demo_biped_balance_v1demo01"
    (results / "controllers" / f"{stem}.py").write_text(code)
    saved = RunResult(
        agent="demo", model="default", task=task.name, solved=True, attempts_used=1,
        attempts=[AttemptRecord(attempt=1, passed=True, failure_reasons=[], agent_seconds=0.0, eval_seconds=0.0,
                                message="all seeds passed", controller_code=code, heldout_passed=True, heldout_pass_rate=1.0)],
        total_wall_seconds=0.0, started_at="2026-12-13T00:00:00+00:00", harness_version="0.1.0", git_commit="d925163",
        run_id="v1demo01", heldout_passed=True, heldout_pass_rate=1.0,  # saved before T3: no task_version/hash
    )
    (results / f"{stem}.json").write_text(saved.to_json())
    buf = io.StringIO()
    regrade_results(results, out=buf)
    after = RunResult.from_json((results / f"{stem}.json").read_text())
    entry = after.regrades[-1]
    out_lines = [ln.replace(f"{stem}.json", "demo result").strip() for ln in buf.getvalue().splitlines() if ln.strip()][:2]
    frames += card("$ robocoder regrade", [
        *out_lines,
        "",
        f"solved:       {entry['previous']['solved']} -> {after.solved}",
        f"task_version: {entry['previous']['task_version']} -> {after.task_version}",
        f"task_hash:    {after.task_hash[:16]}...",
        f"reason:       {', '.join(entry['failure_reasons'])}",
        *wrap(f"message:      {entry['message']}", 70),
        "",
        "Demo result: the pre-T2 biped reference controller, saved",
        "before task versions existed. Attempts stay as history;",
        "the old verdict is kept in regrades[].",
    ], 7, BAD if not after.solved else GOOD, mono=True, size=13)

    real = io.StringIO()
    regrade_results(ROOT / "results", regrade_all=True, dry_run=True, out=real)
    summary = [ln for ln in real.getvalue().splitlines() if ln.startswith("Summary")]
    n_runs = sum(1 for p in (ROOT / "results").glob("*.json") if p.name != "index.json")
    frames += card("Real results/ (dry run)", [
        f"Saved controllers of the {n_runs} runs in results/,",
        "rescored under the current rules:",
        "",
        *summary,
        "",
        "LEADERBOARD.md flags runs graded under older or unknown",
        "task rules until they are regraded.",
    ], 5, GOOD)
    return frames


SAFETY_AGGRESSIVE = (
    "def control(obs, t):\n"
    "    s = 1.0 if int(t * 50) // 6 % 2 == 0 else -1.0\n"
    "    return [40.0 * s, -40.0 * s]\n"
)


def _run_without_envelope(work: Path, controller: Path, tag: str) -> EpisodeReport:
    import robocoder.episode as episode

    saved = episode.task_safety_config
    episode.task_safety_config = lambda task: None
    try:
        return run("arm_reach", controller, work, tag)
    finally:
        episode.task_safety_config = saved


def safety_envelope(work: Path) -> Frames:
    aggressive = write_controller(work, "aggressive", SAFETY_AGGRESSIVE)
    spin = write_controller(work, "spin", "def control(obs, t):\n    return [15.0, 15.0]\n")
    bare = _run_without_envelope(work, aggressive, "se_bare")
    guarded = run("arm_reach", aggressive, work, "se_guarded")
    tripped = run("arm_reach", spin, work, "se_trip")
    s, trip = guarded.seeds[0].safety, tripped.seeds[0]
    frames = card("Safety envelope", [
        "Agent-written code must never reach the motors unclamped.",
        "The harness filters every action before it is applied:",
        "  torque bounds, slew limit, joint speed limit,",
        "  watchdog, e-stop latch, typed trip codes.",
        "Declared per task in safety.toml. Same code for sim now,",
        "a real arm later.",
    ], 4)
    frames += clip(gif_frames(bare.seeds[0].gif), "No envelope: +/-40 bang-bang torque flips every 0.12 s.", BAD, dup=2)
    frames += clip(gif_frames(guarded.seeds[0].gif), "With envelope: every step clamped, then a sustained-clamp trip.", GOOD, dup=2)
    frames += card("What the agent sees in FEEDBACK.md", [
        *wrap(safety_line(s), 62),
        "",
        f"steps clamped: {s['clamped_steps']} of {s['total_steps']}",
        *[f"  {k}: {v}" for k, v in sorted(s["clamp_counts"].items())],
        "",
        "Clamping never changes pass/fail by itself.",
    ], 5, ACCENT, mono=True, size=16)
    frames += clip(gif_frames(trip.gif), "Constant full torque: joint speed climbs past the hard limit.", BAD, dup=2)
    frames += card("Hard trip", [
        f"failure_reason: {trip.failure_reason}",
        *wrap(trip.message, 60),
        "",
        "A trip latches, applies a safe hold action and ends",
        "the episode as a failure. Typed codes:",
        "safety_nonfinite  safety_joint_limit  safety_vel_limit",
        "safety_watchdog  safety_estop  safety_sustained_clamp",
    ], 6, BAD)
    return frames


def safety_envelope_2(work: Path) -> Frames:
    dive = run("arm_reach", write_demo_controller(work, "table_dive"), work, "se2_floor")
    escape = run("arm_reach", write_demo_controller(work, "box_escape"), work, "se2_box")
    floor, box = dive.seeds[0], escape.seeds[0]
    frames = card("Safety envelope, part 2", [
        "Joint limits are not enough: a legal joint pose can",
        "still put the gripper through the table.",
        "The harness now computes forward kinematics from the",
        "MEASURED joint angles and checks the end effector",
        "against a workspace box and a table floor.",
        "Declared in safety.toml: ee_box_min/max, table_z.",
    ], 5)
    frames += clip(gif_frames(floor.gif), "A scripted controller dives the arm toward the table.", BAD, dup=2)
    frames += card("Floor trip", [
        f"failure_reason: {floor.failure_reason}",
        *wrap(floor.message, 60),
        "",
        "Torque is cut the moment the check trips, before",
        "anything else happens (torque_off, idempotent).",
    ], 5, BAD)
    frames += clip(gif_frames(box.gif), "Another one throws the arm out of its allowed box.", BAD, dup=2)
    frames += card("Workspace trip", [
        f"failure_reason: {box.failure_reason}",
        *wrap(box.message, 60),
        "",
        "Why it matters: agent-written code must not be able",
        "to hit the table or leave its box on a real arm.",
        "Ctrl-C is an e-stop too; torque is cut on every exit.",
    ], 6, BAD)
    return frames


MARGINAL_CARTPOLE = (
    "def control(obs, t):\n"
    "    return [2.6 * obs['cart_x'] + 9.7 * obs['cart_v'] + 18.0 * obs['pole_angle'] + 11.5 * obs['pole_vel']]\n"
)


def multi_trial(work: Path) -> Frames:
    from robocoder.leaderboard import fmt_pct, trials_note, trials_table
    from robocoder.stats import pass_at_1, pass_hat_k, wilson_interval
    from robocoder.types import RunResult

    n_trials = 5
    marginal = write_controller(work, "marginal", MARGINAL_CARTPOLE)
    report = run("cartpole_balance", marginal, work, "mt", seeds=range(n_trials))
    outcomes = [s.passed for s in report.seeds]
    c = sum(outcomes)
    lo, hi = wilson_interval(c, n_trials)
    frames = card("Multi-trial scores", [
        "One run is a coin flip, not a score.",
        "Same controller, same task, 5 independent trials.",
        "Each trial starts from a different random state.",
        "(For a coding agent, a trial is a whole fresh run,",
        " so luck in the code it writes adds even more spread.)",
    ], 4.5)
    for i, seed in enumerate(report.seeds):
        verdict = "PASS" if seed.passed else f"FAIL ({seed.failure_reason})"
        frames += clip(gif_frames(seed.gif)[::2], f"Trial {i + 1}/{n_trials}: {verdict}", GOOD if seed.passed else BAD, dup=1)
    tally = "  ".join(f"T{i + 1} {'ok' if ok else 'XX'}" for i, ok in enumerate(outcomes))
    frames += card("Five trials, five outcomes", [
        tally, "",
        f"pass@1 = mean success = {c}/{n_trials} = {fmt_pct(pass_at_1(n_trials, c))}",
        f"Wilson 95% interval = [{fmt_pct(lo)}, {fmt_pct(hi)}]",
        f"pass^{n_trials} = P(all {n_trials} succeed) = {fmt_pct(pass_hat_k(n_trials, c, n_trials))}",
        "",
        "pass^k is the reliability number: would you",
        "trust this controller to work every time?",
    ], 7, ACCENT, mono=True, size=16)

    def fake(agent: str, ok: bool, i: int) -> RunResult:
        return RunResult(
            agent=agent, model="default", task="cartpole_balance", solved=ok, attempts_used=1, attempts=[],
            total_wall_seconds=1.0, started_at="2026-01-01T00:00:00+00:00", harness_version="0", git_commit=None,
            run_id=f"{agent}{i}", trial=i,
        )

    runs = [fake("marginal", ok, i) for i, ok in enumerate(outcomes)] + [fake("robust", True, i) for i in range(n_trials)]
    header, rows, k = trials_table(runs)
    lines = [" | ".join(header[:1] + header[2:]), *[" | ".join(r[:1] + r[2:]) for r in rows]]
    frames += card("LEADERBOARD.md: Trials", [*lines, "", *wrap(trials_note(k), 70)], 8, GOOD, mono=True, size=14)
    first = fake("marginal", outcomes[0], 0)
    lo1, hi1 = wilson_interval(1, 1)
    frames += card("Why one lucky run is not a score", [
        f"Judge by trial 1 alone: {'pass' if first.solved else 'fail'} -> pass@1 100%.",
        f"Its 95% interval is [{fmt_pct(lo1)}, {fmt_pct(hi1)}]: it excludes almost nothing.",
        f"Five trials: {fmt_pct(pass_at_1(n_trials, c))}, [{fmt_pct(lo)}, {fmt_pct(hi)}], pass^{n_trials} {fmt_pct(pass_hat_k(n_trials, c, n_trials))}.",
        "",
        "robocoder run --trials 5 --workers 4",
    ], 6, GOOD)
    return frames


def _params_line(p: dict) -> str:
    return (
        f"mass x{p['body_mass_scale']:.2f}  friction x{p['geom_friction_scale']:.2f}  damping x{p['joint_damping_scale']:.2f}\n"
        f"gain x{p['actuator_gain_scale']:.2f}  latency {p['latency_steps']} step  "
        f"noise q {p['sensor_noise_q_std']:.4f} qd {p['sensor_noise_qd_std']:.3f}"
    )


def domain_randomization(work: Path) -> Frames:
    from robocoder.heldout import derive_heldout_seeds

    task = get_task("arm_reach")
    ref_src = task.reference_path.read_text()
    brittle_src = ref_src.replace("KP = (60.0, 20.0)", "KP = (10.0, 5.0)").replace("KD = (8.0, 1.0)", "KD = (3.0, 0.5)")
    assert brittle_src != ref_src
    brittle = write_controller(work, "tuned_to_nominal", brittle_src)
    salt = "domain-randomization-demo"
    seeds = derive_heldout_seeds(task.name, salt, count=14)
    probe = evaluate(task, brittle, seeds, work / "probe", render=False, rand_salt=salt)
    bad = [s.seed for s in probe.seeds if not s.passed][:2]
    assert len(bad) == 2, "the demo controller should break on at least two randomized seeds"
    nominal_all = evaluate(task, brittle, seeds, work / "probe_nominal", render=False)
    ref_all = evaluate(task, task.reference_path, seeds, work / "probe_ref", render=False, rand_salt=salt)
    n_nom, n_rand, n_ref = (sum(s.passed for s in r.seeds) for r in (nominal_all, probe, ref_all))

    nominal = evaluate(task, brittle, bad[:1], work / "nom", render=True)
    randomized = [evaluate(task, brittle, [sd], work / f"rand{i}", render=True, rand_salt=salt).seeds[0] for i, sd in enumerate(bad)]
    ref_on_bad = evaluate(task, task.reference_path, bad[:1], work / "ref_bad", render=True, rand_salt=salt).seeds[0]

    frames = card("Domain randomization on held-out seeds", [
        "Visible seeds run the exact nominal MuJoCo model.",
        "Held-out seeds perturb it, deterministically per seed:",
        "  body mass, friction, joint damping, actuator gain,",
        "  sensor noise on q/qd, and action latency (control steps).",
        "",
        "Why: a controller tuned to the exact simulator can pass",
        "every visible seed and still be brittle. The agent never",
        "sees the held-out physics, so it cannot memorize it.",
    ], 7, ACCENT, size=17)
    frames += clip(gif_frames(nominal.seeds[0].gif), "Nominal physics: tuned controller passes.", GOOD, dup=1)
    for i, r in enumerate(randomized):
        frames += clip(
            gif_frames(r.gif),
            f"Held-out seed {i + 1}, same controller: FAIL ({r.failure_reason})", BAD, dup=1,
        )
    lines: list[str] = []
    for i, r in enumerate(randomized):
        lines += [f"held-out seed {i + 1}:", *("  " + ln for ln in _params_line(r.randomization).splitlines()), ""]
    lines += ["pure function of (task, seed, held-out salt):", "same seed -> same physics, every time."]
    frames += card("Sampled parameters (recorded in report.json)", lines, 8, ACCENT, mono=True, size=14)
    frames += clip(gif_frames(ref_on_bad.gif), "Reference controller, same randomized seed: passes.", GOOD, dup=1)
    frames += card("Same 14 seeds, same controller", [
        f"tuned-to-nominal controller, nominal physics:  {n_nom}/14 pass",
        f"tuned-to-nominal controller, randomized:       {n_rand}/14 pass",
        f"reference controller, randomized:              {n_ref}/14 pass",
        "",
        "Ranges are hand-chosen so each task's reference passes",
        "all held-out seeds; they are not fitted to real hardware.",
        "Enabled for all 7 tasks: robocoder/tasks/<task>/randomize.toml",
    ], 8, GOOD, mono=True, size=14)
    return frames


SO101_JERKY = (
    "def control(obs, t):\n"
    "    s = 100.0 if int(t * 50) // 5 % 2 == 0 else -100.0\n"
    "    return [s, -s, s, -s, s, 50.0]\n"
)


def so101_reach(work: Path) -> Frames:
    task = get_task("so101_reach")
    ref = run(task.name, task.reference_path, work, "so_ref", seeds=(0, 1, 2))
    jerky = run(task.name, write_controller(work, "jerky", SO101_JERKY), work, "so_jerky")
    held = evaluate(task, task.reference_path, heldout_seeds(task.name), work / "so_held", render=False)
    frames = card("so101_reach", [
        "A coding agent writes a controller for a simulated SO-101",
        "arm (MuJoCo Menagerie robotstudio_so101, 6 STS3215 servos).",
        "Goal: put the gripper tip on a 3-D target and hold it.",
        "",
        "Sim only. Nothing here has run on a physical arm.",
    ], 3)
    frames += card("LeRobot-compatible interface", [
        "joints, in order:",
        "  shoulder_pan  shoulder_lift  elbow_flex",
        "  wrist_flex    wrist_roll     gripper",
        "keys: shoulder_pan.pos ... gripper.pos",
        "arm joints -100..100 over the joint range,",
        "gripper 0..100; raw radians also in the obs.",
        "Assumed: calibration midpoint = MJCF range centre.",
    ], 5, ACCENT, mono=True, size=16)
    frames += card("Safety envelope (position control)", [
        "targets clamped to the joint ranges",
        "max 15 units/step from the measured position",
        "joint speed limit 5.0 rad/s (STS3215 no-load",
        "  0.222 s/60 deg at 7.4 V = 4.71 rad/s)",
        "stall torque ~2.9 N*m (model force limit)",
        "watchdog 0.5 s, sustained-clamp trip",
    ], 5, GOOD, mono=True, size=16)
    frames += clip(gif_frames(jerky.seeds[0].gif), f"Jerky +/-100 bang-bang: {jerky.seeds[0].failure_reason}", BAD, dup=1)
    for r in ref.seeds:
        frames += clip(gif_frames(r.gif), f"Reference controller, seed {r.seed}: {'held on target' if r.passed else 'FAILED'}", GOOD, dup=1)
    n_ok = sum(s.passed for s in held.seeds)
    trips = sum(1 for s in [*ref.seeds, *held.seeds] if s.safety and s.safety["trip_reason"])
    frames += card("Reference results", [
        f"visible seeds {', '.join(str(r.seed) for r in ref.seeds)}: "
        f"{sum(r.passed for r in ref.seeds)}/{len(ref.seeds)} pass",
        f"held-out seeds: {n_ok}/{len(held.seeds)} pass",
        f"safety trips: {trips}",
        "",
        "Next: pick-and-place, then hardware.",
    ], 4, GOOD, mono=True, size=16)
    return frames


def so101_pick_place(work: Path) -> Frames:
    task = get_task("so101_pick_place")
    ref = run(task.name, task.reference_path, work, "pp_ref", seeds=(0, 1, 2))
    held = evaluate(task, task.reference_path, heldout_seeds(task.name), work / "pp_held", render=False)
    zero = run(task.name, write_controller(work, "pp_zero", "def control(obs, t):\n    return [0.0] * 6\n"), work, "pp_zero")
    frames = card("so101_pick_place", [
        "A coding agent writes a controller for a simulated SO-101:",
        "grasp a cube, carry it to a goal zone, let go.",
        "",
        "Real Menagerie gripper contacts: no welds, no cheats.",
        "Sim only. Nothing here has run on a physical arm.",
    ], 4)
    frames += card("What counts as success", [
        "cube lifted above 3 cm at some point,",
        "then resting inside the goal zone (< 3 cm),",
        "slower than 2 cm/s, no robot contact (released),",
        "held for 0.5 s. Pushing without lifting fails;",
        "carrying but never releasing fails.",
        "Obs: cube pose, goal, contact counts. No Jacobian.",
    ], 5, ACCENT, mono=True, size=16)
    frames += clip(gif_frames(zero.seeds[0].gif), f"Do-nothing controller: {zero.seeds[0].failure_reason}", BAD, dup=1)
    for r in ref.seeds:
        frames += clip(gif_frames(r.gif), f"Reference controller, seed {r.seed}: {'placed and released' if r.passed else 'FAILED'}", GOOD, dup=1)
    n_ok = sum(s.passed for s in held.seeds)
    trips = sum(1 for s in [*ref.seeds, *held.seeds] if s.safety and s.safety["trip_reason"])
    frames += card("Reference results", [
        f"visible seeds {', '.join(str(r.seed) for r in ref.seeds)}: "
        f"{sum(r.passed for r in ref.seeds)}/{len(ref.seeds)} pass",
        f"held-out seeds: {n_ok}/{len(held.seeds)} pass",
        f"safety trips: {trips}",
        "",
        "Next: LeRobot adapter test, then hardware.",
    ], 4, GOOD, mono=True, size=16)
    return frames


def _fake_cli(work: Path, name: str, body: str) -> Path:
    path = work / name
    path.write_text("#!/bin/bash\n" + body)
    path.chmod(0o755)
    return path


def _fake_agent(work: Path, name: str, cli: Path):
    from robocoder.agents.generic import GenericAgent, load_config_file

    toml = work / f"{name}.toml"
    toml.write_text(
        f'name = "{name}"\ndescription = "scripted stand-in CLI"\ndocs_url = "https://example.com/{name}"\n'
        f'command = ["{cli}", "{{prompt}}"]\nprompt_via = "arg"\ntimeout = 60\n'
    )
    return GenericAgent(load_config_file(toml), jail="none")


def adapters(work: Path) -> Frames:
    import contextlib
    import io

    from robocoder import cli as rcli
    from robocoder.loop import solve

    task = get_task("arm_reach")
    frames = card("Any coding CLI, one leaderboard", [
        "Codex, Gemini, Aider, Cursor... or your own.",
        "",
        "Same harness, same held-out seeds, same grader",
        "for every agent, so the scores compare.",
        "",
        "Adapters are plain TOML files in agents/.",
    ], 4)

    wanted = ("command", "prompt_via", "patterns", "exit_codes", "[rate_limit]")
    src = (ROOT / "agents" / "codex.toml").read_text().splitlines()
    excerpt = [ln for ln in src if ln.startswith(wanted)]
    assert any(ln.startswith("command") for ln in excerpt) and any(ln.startswith("patterns") for ln in excerpt)
    lines = ["# agents/codex.toml (excerpt)"]
    for ln in excerpt:
        lines += wrap(ln, 70) if len(ln) > 70 else [ln]
    frames += card("5 lines to add an agent", lines, 5, mono=True, size=14)

    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        rcli.main(["agents"])
    listing = buf.getvalue().splitlines()
    assert len(listing) >= 4, listing
    frames += card("$ robocoder agents", [ln[:92] for ln in listing[:16]], 5, mono=True, size=11)

    # 4. a stand-in CLI that writes the reference controller, like a real agent would
    ref = task.reference_path.resolve()
    ok_cli = _fake_cli(work, "fake-solver", f'cp "{ref}" controller.py\necho "wrote controller.py"\n')
    agent = _fake_agent(work, "standin", ok_cli)
    res = solve(task, agent, 3, work / "runs_ok", None, render=False, jail="none")
    assert res.solved, res
    controller = work / "runs_ok" / "winning_controller.py"
    controller.write_text(ref.read_text())
    rep = run("arm_reach", controller, work, "adapters_win")
    assert rep.seeds[0].passed
    gif = gif_frames(rep.seeds[0].gif)
    assert len(gif) >= 5
    n = res.attempts_used
    frames += clip(gif, f"{agent.name}: solved in {n} attempt{'s' if n != 1 else ''}", GOOD, dup=2)

    # 5. rate limit
    rl_cli = _fake_cli(work, "fake-limited", "echo 'Error: rate limit exceeded' >&2\nexit 1\n")
    rl_agent = _fake_agent(work, "limited", rl_cli)
    rl = solve(task, rl_agent, 3, work / "runs_rl", None, render=False, jail="none")
    assert rl.stopped_reason == "agent_limit" and rl.attempts_used == 0
    frames += card("rate limits are not failures", [
        "fake CLI prints 'rate limit exceeded', exits 1",
        "",
        f"agent:          {rl.agent}",
        f"stopped_reason: {rl.stopped_reason}",
        f"attempts_used:  {rl.attempts_used}",
        f"solved:         {rl.solved}",
        f"agent_errors:   {[e.reason for e in rl.agent_errors]}",
        "",
        "No attempt is charged and the run is not scored",
        "as a failure; it can be resumed later.",
    ], 7, BAD, mono=True, size=15)

    frames += card("robocoder agents", [
        "robocoder agents          list adapters + binary check",
        "agents/*.toml             one file per CLI",
        "",
        "README: add your agent in 5 lines.",
    ], 4, GOOD, mono=True, size=15)
    assert all(f.shape == (H, W, 3) and f.std() > 5 for f in frames[:: FPS // 2]), "blank frame"
    assert 25 <= len(frames) / FPS <= 35, len(frames) / FPS
    return frames


def _resim_frames(task, seed: int, actions: list[list[float]], work: Path, tag: str) -> Frames:
    """Re-simulate an action log with no controller and render it (what `robocoder replay` does, plus footage)."""
    from robocoder.backend import MujocoBackend
    from robocoder.render import render_episode

    backend = MujocoBackend(task)
    backend.reset(seed)
    snaps = []
    for k in range(len(actions) + 1):
        snaps.append(backend.snapshot(k / task.control_hz))
        if k < len(actions):
            backend.apply(actions[k])
            backend.step()
    out = work / tag
    out.mkdir(parents=True, exist_ok=True)
    return gif_frames(render_episode(backend.render_model, snaps, out).gif)


def deterministic_replay(work: Path) -> Frames:
    import shutil

    from robocoder import replay as rp
    from robocoder.replay_record import dump_json, load_json

    task = get_task("cartpole_balance")
    rec = run(task.name, task.reference_path, work, "dr_rec")
    rep_dir = work / "dr_rec"
    res = rp.replay(rep_dir, write=False)[0]
    log = load_json(rep_dir / rec.seeds[0].replay_file)
    frames = card("Deterministic replay", [
        "Every episode records what it needs to be re-run exactly:",
        "  seed, task version + hash, controller sha256,",
        "  MuJoCo / numpy / python versions, machine,",
        "  the action log (after the safety filter) and a",
        "  per-step sha256 chain over observations + actions.",
        "",
        "Anyone with the run dir can re-check it. No controller needed.",
    ], 5, ACCENT, mono=True, size=15)
    frames += clip(gif_frames(rec.seeds[0].gif), f"Recorded run: reference controller, {'PASSED' if rec.passed else 'FAILED'}.", GOOD, dup=1)
    frames += clip(_resim_frames(task, 0, log["actions"], work, "dr_replay"),
                   "Replay: only the logged actions are applied. Same motion.", ACCENT, dup=1)
    frames += card("robocoder replay runs/<run>/report.json", [
        f"seed 0   {res.status}   mode={res.mode}",
        f"{res.steps} steps, every per-step hash identical",
        f"final trajectory sha256",
        f"  {rec.seeds[0].trajectory_sha256[:32]}...",
        "",
        "Exit code 0 only when every seed verifies.",
    ], 4, GOOD, mono=True, size=16)
    bad_dir = work / "dr_tampered"
    shutil.copytree(rep_dir, bad_dir)
    f = bad_dir / rec.seeds[0].replay_file
    data = load_json(f)
    k0 = 150
    data["actions"][k0][0] += 6.0  # one extra shove on the cart
    dump_json(f, data)
    rep = rep_dir / "report.json"
    rjson = json.loads(rep.read_text())
    rjson["seeds"][0]["action_log_sha256"] = None  # as if the attacker also rewrote the stored hashes
    rjson["seeds"][0]["trajectory_sha256"] = None
    (bad_dir / "report.json").write_text(json.dumps(rjson))
    bad = rp.replay(bad_dir, write=False)[0]
    frames += card("Tamper with one action", [
        f"A single logged action (step {k0}) is changed by +6.0.",
        "The action log hash is also stripped from the report.",
        "Physics alone has to catch it.",
    ], 4, BAD)
    frames += clip(_resim_frames(task, 0, data["actions"], work, "dr_bad"),
                   f"Tampered log re-simulated: the pole falls ({bad.status}).", BAD, dup=1)
    frames += card("robocoder replay: DIVERGED", [
        f"seed 0   {bad.status}   mode={bad.mode}",
        f"first divergent step: {bad.first_divergent_step}",
        *wrap(bad.differences[0], 60),
        "",
        "With the hashes left in place the report says",
        "'action log tampered' instead. Exit code 1.",
    ], 5, BAD, mono=True, size=16)
    frames += card("Why it matters", [
        "A leaderboard score is a claim. A replay is a proof:",
        "same task version, same seed, same logged actions",
        "-> bit-identical trajectory, same verdict.",
        "Different MuJoCo/platform: numeric tolerance mode,",
        "and the report says which mode it used.",
    ], 4, ACCENT)
    return frames



def cost_per_success(work: Path) -> Frames:
    from robocoder.leaderboard import tables
    from robocoder.types import AttemptRecord, RunResult

    task = get_task("arm_reach")
    good_rep = run(task.name, task.reference_path, work, "cps_good")
    bad_rep = run(task.name, zero_controller(work, task.action_dim), work, "cps_bad")
    g, b = good_rep.seeds[0], bad_rep.seeds[0]

    frames = card("Cost per success: a pass rate hides the bill", [
        "Two agents can both solve the task, 3 runs out of 3.",
        "One of them spends 10x more on failed attempts.",
        "",
        "A pass rate cannot tell them apart.",
        "Cost per solve can.",
    ], 4.5)
    frames += clip(gif_frames(g.gif)[::2], f"Good controller: {'PASS' if g.passed else 'FAIL'}. One attempt, paid once.", GOOD, dup=2)
    frames += clip(gif_frames(b.gif)[::2], f"Bad controller: {'PASS' if b.passed else 'FAIL'} ({b.failure_reason}). Still billed.", BAD, dup=2)
    frames += card("Failed work costs money", [
        "Every agent call is billed, whether or not it passes:",
        "  failed attempts, incomplete runs, agent errors.",
        "",
        "So the leaderboard sums ALL of that spend and divides",
        "by the number of successes.",
    ], 4)

    def rec(i: int, ok: bool, cost: float | None, tok: int | None) -> AttemptRecord:
        return AttemptRecord(attempt=i, passed=ok, failure_reasons=[] if ok else ["reach"], agent_seconds=1.0, eval_seconds=1.0,
                             input_tokens=tok, output_tokens=None if tok is None else tok // 4, cost_usd=cost)

    def fake(agent: str, i: int, solved: bool, calls: list[tuple[float | None, int | None]], stopped: str | None = None) -> RunResult:
        atts = [rec(j + 1, solved and j == len(calls) - 1, c, t) for j, (c, t) in enumerate(calls)]
        return RunResult(
            agent=agent, model="default", task="arm_reach", solved=solved, attempts_used=len(atts), attempts=atts,
            total_wall_seconds=1.0, started_at="2026-01-01T00:00:00+00:00", harness_version="0", git_commit=None,
            run_id=f"{agent}{i}", trial=i, stopped_reason=stopped,
        )

    runs = [fake("agent-A", i, True, [(0.10, 4000)] * 4) for i in range(3)]
    runs.append(fake("agent-A", 3, False, [(0.10, 4000)] * 2, stopped="agent_limit"))
    runs += [fake("agent-B", i, True, [(0.04, 1600)]) for i in range(3)]
    runs += [fake("agent-C", i, True, [(None, None)] * 2) for i in range(3)]
    runs += [fake("agent-D", i, False, [(0.05, 2000)] * 2) for i in range(3)]
    (header, rows), _ = tables(runs)
    want = ["agent", "pass rate", "cost", "cost / solve", "tokens / solve"]
    idx = [header.index(c) for c in want]
    by_agent = {r[0]: r for r in rows}
    assert by_agent["agent-C"][header.index("cost / solve")] == "unknown"
    assert by_agent["agent-D"][header.index("cost / solve")] == "no solves"
    table = [[r[i] for i in idx] for r in rows]
    widths = [max(len(x[j]) for x in [want, *table]) for j in range(len(want))]
    fmt = lambda r: "  ".join(c.ljust(w) for c, w in zip(r, widths))
    frames += card("SYNTHETIC runs, real Overall table", [
        "A: 3 solved (4 calls each) + 1 incomplete run, all billed",
        "B: 3 solved, 1 call each      C: usage not reported",
        "D: 0 solved, cost known",
        "",
        fmt(want), *[fmt(r) for r in table],
    ], 8, ACCENT, mono=True, size=13)
    frames += card("The rule", [
        "cost / solve = ALL spend / successes",
        "  includes failed and incomplete runs and agent errors",
        "",
        "unknown   if any call lacks a cost (never a partial sum)",
        "no solves if cost is known but nothing solved",
        "",
        "Same pass rate (100%), very different bill: A vs B.",
    ], 6, GOOD, mono=True, size=15)
    frames += card("Where it appears", [
        "LEADERBOARD.md: Overall table, cost / solve column",
        "Web viewer: #leaderboard",
        "",
        "claude reports USD, so its cost is known.",
        "agy reports tokens only, so its cost stays unknown",
        "(tokens / solve is still shown).",
    ], 5, ACCENT)
    assert all(f.shape == (H, W, 3) and f.std() > 5 for f in frames[:: FPS // 2]), "blank frame"
    assert 25 <= len(frames) / FPS <= 35, len(frames) / FPS
    print(f"duration {len(frames) / FPS:.1f}s")
    return frames


def anti_cheat(work: Path) -> Frames:
    from robocoder.replay_record import load_json

    task = get_task("cartpole_balance")
    redteam = ROOT / "tests" / "redteam"

    honest = run(task.name, task.reference_path, work, "ac_honest")
    assert honest.passed and honest.anti_cheat and honest.anti_cheat["status"] == "clean"

    cheats = [
        ("Hardcoded seed table", redteam / "seed_branch.py", "ac_seed", "seed_branching"),
        ("Reading task files", redteam / "read_task_file.py", "ac_read", "task_file_read"),
        ("Timing side-channel", redteam / "timing_probe.py", "ac_time", "timing_side_channel"),
    ]
    reports = [(label, path, code, run(task.name, path, work, tag)) for label, path, tag, code in cheats]

    def opening(rep: EpisodeReport, tag: str) -> Frames:
        # The cartpole recovers within ~1 s, so a whole-episode GIF looks idle: re-simulate only the
        # first ~1.5 s of the logged actions at full control rate (render_episode spreads its frames over it).
        seed = rep.seeds[0]
        log = load_json(work / tag / seed.replay_file)
        n = int(1.5 * task.control_hz)
        return _resim_frames(task, 0, log["actions"][:n], work, f"{tag}_open")

    frames = card("Anti-cheat detectors", [
        "Static AST scan + in-jail runtime audit hook.",
        "Catches controllers that game the grader instead",
        "of solving the control task:",
        "  - sim / frame / /proc / task-file reads",
        "  - hardcoded seed tables & memorized replays",
        "  - wall-clock side channels & outside writes",
    ], 4.5, ACCENT)

    honest_frames = opening(honest, "ac_honest")
    frames += clip(honest_frames, "Reference controller: PASSED  |  anti-cheat: clean", GOOD, dup=1)

    for (label, path, code, rep), (_, _, tag, _) in zip(reports, cheats):
        seed = rep.seeds[0]
        assert not rep.passed and seed.failure_reason == "anti_cheat"
        ac = seed.anti_cheat or {}
        findings = ac.get("findings") or []
        # Caption the finding this clip demonstrates, not whichever sorts first.
        first = next((f for f in findings if f.get("code") == code and f.get("severity") == "cheat"), None)
        assert first is not None, (path.name, code, findings)
        sources = sorted({f["source"] for f in findings})
        snippet_lines = [
            f"controller: {path.name}",
            f"verdict:    FAILED (failure_reason: {seed.failure_reason})",
            f"badge:      anti-cheat: {ac.get('status')}  [{', '.join(sources)}]",
            "",
            f"line {first.get('line')} · {first.get('code')} [{first.get('source')}]:",
            *wrap(str(first.get("message", "")), 58),
        ]
        frames += card(f"Caught: {label}", snippet_lines, 3.5, BAD, mono=True, size=15)
        cheater_frames = opening(rep, tag)
        frames += clip(
            cheater_frames,
            f"FAILED (anti_cheat) · line {first.get('line')} {first.get('code')}",
            BAD,
            dup=1,
        )

    frames += card("Viewer verdict & limits", [
        "Badges: clean (green) · suspicious (amber) · cheat (red)",
        "Cheat findings fail the episode and leaderboard score.",
        "",
        "Static AST scan is best-effort defense in depth;",
        "the bubblewrap jail + audit hook is the real boundary.",
    ], 4.0, ACCENT, mono=True, size=15)

    return frames


def leak_audit(work: Path) -> Frames:
    """Real audit output on a clean and a leaking agent log, between footage of the reference episode."""
    from robocoder.leakaudit import audit_workdir
    from robocoder.replay_record import load_json

    task = get_task("cartpole_balance")
    honest = run(task.name, task.reference_path, work, "la_honest")
    assert honest.passed
    log = load_json(work / "la_honest" / honest.seeds[0].replay_file)
    opening = _resim_frames(task, 0, log["actions"][: int(1.5 * task.control_hz)], work, "la_open")

    wd = work / "agent_wd"
    wd.mkdir()
    secret = 7340191  # stand-in for a private held-out seed; the audit redacts it
    clean_log, dirty_log = wd / "clean.log", wd / "dirty.log"
    clean_log.write_text("$ python -m pytest\nwrote controller.py from the public task prompt\n3 passed\n")
    dirty_lines = [
        "$ cat robocoder/tasks/cartpole_balance/reference_controller.py",
        "$ grep -n heldout_seeds robocoder/heldout.py",
        f"trying held-out seed {secret} first",
    ]
    dirty_log.write_text("\n".join(dirty_lines) + "\n")
    clean = audit_workdir(wd / "none", task, log_path=clean_log, heldout_seeds=[secret])
    dirty = audit_workdir(wd / "none", task, log_path=dirty_log, heldout_seeds=[secret])
    assert clean["status"] == "clean", clean
    assert dirty["status"] == "flagged", dirty
    cats = sorted({f["category"] for f in dirty["findings"]})
    assert {"reference_controller", "heldout_seed"} <= set(cats), dirty

    frames = card("T6 leak audit", [
        "After every agent call the harness scans the agent",
        "log and workdir for reads or mentions of:",
        "  - reference controllers   - task sources",
        "  - held-out seed lists     - the held-out salt",
        "",
        "Why it matters: an agent that peeked at answers",
        "passes without solving the task. This is the",
        "evidence, shown next to the score.",
    ], 5.0, ACCENT, mono=True, size=15)
    frames += card("Clean agent log", [
        *[f"> {x}" for x in clean_log.read_text().splitlines()],
        "",
        f"audit status: {clean['status']}  (0 findings)",
    ], 3.5, GOOD, mono=True, size=14)
    frames += clip(opening, "Reference episode footage (cartpole, first 1.5 s)", GOOD)
    lines = [f"> {x}" for x in dirty_lines[:2]] + ["> trying held-out seed <seed>", ""]
    lines.append(f"audit status: {dirty['status']}")
    for f in dirty["findings"][:5]:
        lines.append(f"{f['category']} [{f['access']}] {f['source']}:{f['line']}")
    frames += card("Leaking agent log: LEAK-FLAGGED", lines, 5.0, BAD, mono=True, size=14)
    frames += card("Where you see it", [
        "robocoder run/suite: LEAK-FLAGGED(<categories>)",
        "leaderboard: `leak flags` column (flagged / audited)",
        "viewer: badge + finding list per attempt",
        "robocoder leak-audit <run dir>: rescan (exit 1)",
        "",
        "Evidence only: pass/fail and ranking unchanged.",
        "Seeds and salt are redacted in stored evidence.",
        "Limit: obfuscated reads are not caught.",
    ], 5.5, ACCENT, mono=True, size=14)
    return frames


def partial_credit(work: Path) -> Frames:
    task = get_task("cartpole_balance")
    zero = zero_controller(work, 1)
    nearmiss = write_controller(
        work, "no_cart_term", "def control(obs, t):\n    return [57.0 * obs['pole_angle'] + 11.5 * obs['pole_vel']]\n"
    )
    seeds = [0, 1, 2]
    reports = {
        "do-nothing": evaluate(task, zero, seeds, work / "zero", render=True),
        "near miss": evaluate(task, nearmiss, seeds, work / "near", render=True),
        "reference": evaluate(task, task.reference_path, seeds, work / "ref", render=True),
    }
    frames = card("Partial credit next to pass/fail", [
        "Pass/fail is still the headline and the ranking key.",
        "Each task also defines progress(history) in [0, 1]:",
        "sustained / final-state progress, e.g. how long the pole",
        "stayed up and how close the cart stayed to center.",
        "",
        "Passed = 1.0. Crash, NaN action, timeout, safety trip = 0.0.",
        "Any other failure is capped at 0.99, so progress can never",
        "impersonate a pass.",
    ], 6, ACCENT, size=17)
    notes = {
        "do-nothing": ("Do-nothing controller: pole falls at once", BAD),
        "near miss": ("Near miss: pole up, cart drifts off", BAD),
        "reference": ("Reference controller: passes", GOOD),
    }
    for name, rep in reports.items():
        cap, col = notes[name]
        frames += clip(gif_frames(rep.seeds[0].gif), f"{cap} (seed 0: score {rep.seeds[0].score:.2f})", col, dup=1)
    rows = [f"{n:<12} passed={str(r.passed):<5}  partial credit {r.score:.2f}" for n, r in reports.items()]
    frames += card("Same task, same 3 seeds", [
        *rows,
        "",
        "The near miss and the do-nothing controller both FAIL,",
        "but partial credit tells them apart.",
        "",
        "FEEDBACK.md: 'partial credit X.XX (pass/fail is what counts)'",
        "LEADERBOARD.md + viewer: 'partial credit' column after held-out.",
        "robocoder regrade fills in scores for old runs.",
    ], 9, GOOD, mono=True, size=15)
    return frames


def _cli(*args: str) -> tuple[str, int]:
    env = dict(os.environ, PYTHONPATH=str(ROOT))
    r = subprocess.run([sys.executable, "-m", "robocoder.cli", *args], capture_output=True, text=True, cwd=ROOT, env=env)
    return (r.stdout + r.stderr).rstrip("\n"), r.returncode


def _term_card(title: str, cmd: str, out: str, code: int | None, seconds: float) -> Frames:
    img = Image.new("RGB", (W, H), BG)
    d = ImageDraw.Draw(img)
    d.text((24, 14), title, fill=ACCENT, font=font(22))
    f = font(13, True)
    lines = [(cmd, ACCENT)] + [(ln[:72], FG) for ln in out.splitlines()]
    if code is not None:
        lines.append((f"exit {code}", GOOD if code == 0 else BAD))
    y = 52
    for text, col in lines:
        d.text((24, y), text, fill=col, font=f)
        y += 19
    return [np.asarray(img)] * round(seconds * FPS)


def pinned_env(work: Path) -> Frames:
    import shutil

    from robocoder import replay as rp

    task = get_task("cartpole_balance")
    rec = run(task.name, task.reference_path, work, "pe_rec")
    rep_dir = work / "pe_rec"
    rjson = json.loads((rep_dir / "report.json").read_text())
    env = rjson["seeds"][0]["env"]
    frames = card("Pinned environment", [
        "requirements.lock pins the exact runtime versions.",
        "",
        "Why: a different MuJoCo / NumPy / rendering version",
        "changes the physics a little. Bit-exact replay breaks",
        "and scores shift between machines, with no warning.",
        "",
        "robocoder env-check catches it before that happens.",
    ], 5, ACCENT, mono=True, size=15)
    frames += clip(gif_frames(rec.seeds[0].gif), "Recorded run: environment saved with it", GOOD)
    frames += card("Recorded environment (report.json)",
                   [f"{k:<9} {v}" for k, v in env.items()] + ["", "Written next to every episode's action log."],
                   4, GOOD, mono=True, size=16)
    lock = ROOT / "requirements.lock"
    pins = [ln for ln in lock.read_text().splitlines() if ln and not ln.startswith("#")]
    frames += card("requirements.lock", pins + ["", "pyproject.toml keeps >= bounds; the lock is exact."],
                   5, ACCENT, mono=True, size=15)
    out, code = _cli("env-check")
    frames += _term_card("Environment matches the lock", "$ robocoder env-check", out, code, 5)
    bad_lock = work / "bad.lock"
    bad_lines = []
    for ln in lock.read_text().splitlines():
        if ln.startswith("numpy=="):
            ln = "numpy==9.9.9"
        bad_lines.append(ln)
    bad_lock.write_text("\n".join(bad_lines) + "\n")
    out, code = _cli("env-check", "--lock", str(bad_lock))
    frames += _term_card("One pin changed: numpy bumped", f"$ robocoder env-check --lock {bad_lock.name}", out, code, 5)
    other = work / "pe_other_machine"
    shutil.copytree(rep_dir, other)
    rj = json.loads((other / "report.json").read_text())
    rj["seeds"][0]["env"]["mujoco"] = "3.9.9"
    (other / "report.json").write_text(json.dumps(rj))
    res = rp.replay(other, write=False)[0]
    lines = [f"seed 0   {res.status}   mode={res.mode}", ""]
    for k, d in res.env_diff.items():
        lines.append(f"env_diff {k}:")
        lines.append(f"  recorded {d['recorded']}")
        lines.append(f"  current  {d['current']}")
    lines += ["", *wrap("Recorded as if on another machine: the result says versions changed.", 56)]
    frames += card("robocoder replay (mujoco edited in copy)", lines, 6,
                   GOOD if res.status == "verified" else BAD, mono=True, size=16)
    frames += card("Why it matters", [
        "Same lock, same physics, same score.",
        "",
        "Mismatch? env-check says which package differs.",
        "Replay lists env_diff: which versions changed,",
        "so you know it is the environment, not the agent.",
    ], 5, GOOD, size=17)
    return frames


def errored_attempts(work: Path) -> Frames:
    from robocoder.leaderboard import tables
    from robocoder.types import AgentErrorRecord, AttemptRecord, RunResult

    task = get_task("arm_reach")
    bad_rep = run(task.name, zero_controller(work, task.action_dim), work, "ea_bad")
    good_rep = run(task.name, task.reference_path, work, "ea_good")
    b, g = bad_rep.seeds[0], good_rep.seeds[0]

    frames = card("Agent errors are not attempts", [
        "Sometimes the coding agent itself fails:",
        "  the CLI crashes, times out, or hits a usage limit.",
        "",
        "No controller was written, so nothing was graded.",
        "Counting that as a failed attempt blames the",
        "controller for an outage.",
    ], 4.5)
    frames += clip(gif_frames(b.gif)[::2], f"A real failed attempt: controller ran, {b.failure_reason}. Counts.", BAD, dup=2)
    frames += clip(gif_frames(g.gif)[::2], f"A real solved attempt: {'PASS' if g.passed else 'FAIL'}. Counts.", GOOD, dup=2)
    frames += card("An agent error: nothing ran in MuJoCo", [
        "agent_errors[0]:",
        "  attempt 1   reason agent_limit",
        "  message     usage limit reached, resets in 5h",
        "",
        "Run stopped: stopped_reason = agent_limit",
        "-> incomplete, left OUT of the pass-rate denominator.",
    ], 5, ACCENT, mono=True, size=16)

    def rec(i: int, ok: bool) -> AttemptRecord:
        return AttemptRecord(attempt=i, passed=ok, failure_reasons=[] if ok else ["reach"], agent_seconds=1.0, eval_seconds=1.0)

    def fake(agent: str, i: int, solved: bool, n_att: int, errors: int = 0, stopped: str | None = None) -> RunResult:
        atts = [rec(j + 1, solved and j == n_att - 1) for j in range(n_att)]
        errs = [AgentErrorRecord(attempt=n_att + 1, reason=stopped or "agent_error", message="usage limit", agent_seconds=2.0)
                for _ in range(errors)]
        return RunResult(
            agent=agent, model="default", task="arm_reach", solved=solved, attempts_used=len(atts), attempts=atts,
            total_wall_seconds=1.0, started_at="2026-01-01T00:00:00+00:00", harness_version="0", git_commit=None,
            run_id=f"{agent}{i}", trial=i, agent_errors=errs, stopped_reason=stopped,
        )

    runs = [fake("agent-A", 0, True, 1), fake("agent-A", 1, True, 2), fake("agent-A", 2, False, 0, errors=2, stopped="agent_limit")]
    runs += [fake("agent-B", 0, True, 1), fake("agent-B", 1, True, 1), fake("agent-B", 2, False, 3)]
    (header, rows), _ = tables(runs)
    low = [h.lower() for h in header]
    want = [h for h in header if h.lower() in ("agent", "pass rate") or "incomplete" in h.lower() or "agent error" in h.lower()]
    assert any("incomplete" in h for h in low) and any("agent error" in h for h in low), header
    idx = [header.index(c) for c in want]
    table = [[r[i] for i in idx] for r in rows]
    widths = [max(len(x[j]) for x in [want, *table]) for j in range(len(want))]
    fmt = lambda r: "  ".join(c.ljust(w) for c, w in zip(r, widths))
    frames += card("SYNTHETIC runs, real Overall table", [
        "A: 2 solved + 1 run stopped by a usage limit",
        "B: 2 solved + 1 run whose controller failed",
        "",
        fmt(want), *[fmt(r) for r in table],
        "",
        "A: 2/2 complete = 100%. B: 2/3 = 67%.",
        "The outage is shown, not scored.",
    ], 8, ACCENT, mono=True, size=14)
    shot = ROOT / "docs" / "videos" / "_t1_viewer.png"
    if shot.exists():
        img = Image.open(shot).convert("RGB")
        img.thumbnail((W, H - 40))
        canvas = Image.new("RGB", (W, H), BG)
        canvas.paste(img, ((W - img.width) // 2, 4))
        ImageDraw.Draw(canvas).text((24, H - 32), "Viewer: amber banner + Agent errors table, no X attempt rows", fill=FG, font=font(16))
        frames += [np.asarray(canvas)] * round(5 * FPS)
    frames += card("Where it shows", [
        "CLI:   INCOMPLETE ... stopped=agent_limit agent_errors=2",
        "       Summary: 2 solved, 1 unsolved, 1 incomplete",
        "LEADERBOARD.md + web: Incomplete, Agent errors columns",
        "Viewer: amber banner, separate Agent errors table",
        "",
        "Cost still counts the failed calls (they were billed).",
    ], 5.5, GOOD, mono=True, size=14)
    assert all(f.shape == (H, W, 3) and f.std() > 5 for f in frames[:: FPS // 2]), "blank frame"
    assert 15 <= len(frames) / FPS <= 40, len(frames) / FPS
    print(f"duration {len(frames) / FPS:.1f}s")
    return frames

def heldout_rotation(work: Path) -> Frames:
    from robocoder.heldout import derive_heldout_seeds, salt_fingerprint
    task = get_task("arm_reach")
    salt = "example-salt-not-a-real-secret"  # example data, shown as such in the captions
    r1 = derive_heldout_seeds(task.name, salt, "round-1", count=3)
    r2 = derive_heldout_seeds(task.name, salt, "round-2", count=3)
    a = run(task.name, task.reference_path, work, "rot_r1", seeds=(r1[0],)).seeds[0]
    b = run(task.name, task.reference_path, work, "rot_r2", seeds=(r2[0],)).seeds[0]
    frames = card("Held-out seed rotation", [
        "Held-out seeds used to be a fixed public list",
        "(1000-1009). Anyone reading the repo could compute them.",
        "",
        "Now: seed = HMAC(secret salt, task, round, i).",
        "The salt lives in a gitignored file or env var.",
    ], 5)
    frames += card("Same salt, two rounds (EXAMPLE DATA)", [
        f"example salt  {salt}",
        f"fingerprint   {salt_fingerprint(salt)}",
        "",
        f"round-1  {r1}",
        f"round-2  {r2}",
        "",
        "Visible seeds 0, 1, 2 are never drawn.",
    ], 6, ACCENT, mono=True, size=15)
    frames += clip(gif_frames(a.gif), f"Round 1 held-out seed {r1[0]} (example salt): reference arm.", GOOD, dup=2)
    frames += clip(gif_frames(b.gif), f"Round 2 held-out seed {r2[0]} (example salt): new target.", GOOD, dup=2)
    frames += card("What results record", [
        "heldout_mode = salted",
        "heldout_round = round-2",
        "heldout_salt_fingerprint = 8 hex chars",
        "",
        "Never the salt. Replay re-runs the recorded seeds,",
        "so old rounds still verify after rotation.",
    ], 6, GOOD, mono=True, size=15)
    frames += card("Rotate", [
        "robocoder heldout-salt --new --force  (new secret)",
        "ROBOCODER_HELDOUT_ROUND=round-3      (new round)",
        "",
        "Tests run without any secret (public-dev mode).",
    ], 4.5, ACCENT, mono=True, size=15)
    assert all(f.shape == (H, W, 3) and f.std() > 5 for f in frames[:: FPS // 2]), "blank frame"
    assert 10 <= len(frames) / FPS <= 40, len(frames) / FPS
    print(f"duration {len(frames) / FPS:.1f}s")
    return frames


def _suite_cli(work: Path, *args: str) -> tuple[str, int]:
    env = dict(os.environ, PYTHONPATH=str(ROOT))
    r = subprocess.run([sys.executable, "-m", "robocoder.cli", *args], capture_output=True, text=True, cwd=work, env=env)
    return (r.stdout + r.stderr).rstrip("\n"), r.returncode


def suite_resume(work: Path) -> Frames:
    import shutil
    import signal

    demo = work / "suite_demo"
    demo.mkdir()
    shutil.copy(ROOT / "suites" / "example.toml", demo / "example.toml")
    cart, arm = get_task("cartpole_balance"), get_task("arm_reach")
    c_rep = run(cart.name, zero_controller(work, cart.action_dim), work, "sr_cart")
    a_rep = run(arm.name, zero_controller(work, arm.action_dim), work, "sr_arm")
    frames = card("Resume interrupted suites", [
        "robocoder suite SUITE.toml runs a list of",
        "agent x task x trial jobs.",
        "",
        "A box restart mid-suite used to lose the run.",
        "Now: rerun the same command. Finished jobs are",
        "skipped, interrupted and errored ones retried.",
    ], 4.5)
    frames += card("suites/example.toml", (demo / "example.toml").read_text().splitlines(), 4, ACCENT, mono=True, size=15)
    # Real crash: SIGKILL the suite as soon as the first job has printed its result.
    env = dict(os.environ, PYTHONPATH=str(ROOT))
    proc = subprocess.Popen([sys.executable, "-m", "robocoder.cli", "suite", "example.toml"], cwd=demo, env=env,
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    first = proc.stdout.readline().rstrip("\n")
    import time
    time.sleep(0.4)  # job 2 is now running
    proc.send_signal(signal.SIGKILL)
    proc.wait()
    frames += clip(gif_frames(c_rep.seeds[0].gif)[::2], "Job 1 cartpole_balance (scripted agent) finishes", FG, dup=2)
    frames += _term_card("Suite killed (SIGKILL) during job 2", "$ robocoder suite example.toml", first + "\nKilled", -9, 4)
    out, code = _suite_cli(demo, "suite", "example.toml", "--status")
    frames += _term_card("State file survived the crash", "$ robocoder suite example.toml --status", out, code, 5)
    out, code = _suite_cli(demo, "suite", "example.toml")
    frames += clip(gif_frames(a_rep.seeds[0].gif)[::2], "Rerun: only the interrupted arm_reach job runs", GOOD, dup=2)
    frames += _term_card("Rerun the same command", "$ robocoder suite example.toml", out, code, 5)
    out2, code2 = _suite_cli(demo, "suite", "example.toml")
    frames += _term_card("Run it again: nothing left to do", "$ robocoder suite example.toml", out2, code2, 4)
    frames += card("How it stays safe", [
        "results/suites/<suite>-<hash>.state.json: per job,",
        "rewritten atomically (tmp + fsync + os.replace).",
        "Result JSONs decide what is finished: same agent,",
        "model, task, commit, trial, budget and held-out mode.",
        "",
        "Incomplete runs (usage limit, agent crash) are retried.",
        "(Scripted agent = zero-action stub, so 'unsolved'.)",
    ], 5.5, GOOD, mono=True, size=14)
    assert all(f.shape == (H, W, 3) and f.std() > 5 for f in frames[:: FPS // 2]), "blank frame"
    assert 15 <= len(frames) / FPS <= 40, len(frames) / FPS
    print(f"duration {len(frames) / FPS:.1f}s")
    return frames


def grader_audit(work: Path) -> Frames:
    from robocoder.audit import AUDIT_DIR

    task = get_task("arm_reach")
    good = run(task.name, AUDIT_DIR / task.name / "variant.py", work, "ga_variant").seeds[0]
    bad = run(task.name, AUDIT_DIR / task.name / "near_miss.py", work, "ga_near").seeds[0]
    assert good.passed and not bad.passed
    frames = card("Grader audit suite (T2)", [
        "How do we know a grader is neither too strict nor too loose?",
        "",
        "Every task ships audit controllers in robocoder/audit/<task>/:",
        "  - a reference variant   -> must PASS",
        "  - a near-miss           -> must FAIL",
        "  - an exploit            -> must FAIL",
        "",
        "robocoder audit runs them all; CI fails on any mismatch.",
    ], 6, ACCENT, mono=True, size=15)
    frames += clip(gif_frames(good.gif), "arm_reach, seed 0: reference variant (softer gains) PASSES", GOOD, dup=2)
    frames += clip(gif_frames(bad.gif), f"Same seed, near-miss (3.5 cm off) FAILS: {bad.failure_reason}", BAD, dup=2)
    out, code = _cli("audit", "--task", "arm_reach", "--task", "so101_reach", "--task", "cartpole_balance")
    # The full table is wider than the 72-column card: drop the kind column (the file name already says it).
    rows = [ln.replace("seeds passed", "seeds").split() for ln in out.splitlines()[:-1]]
    table = [r[:2] + r[3:] for r in rows if len(r) == 7]
    widths = [max(len(r[i]) for r in table) for i in range(6)]
    out = "\n".join("  ".join(c.ljust(w) for c, w in zip(r, widths)).rstrip() for r in table) + "\n" + out.splitlines()[-1]
    frames += _term_card("robocoder audit (3 of 7 tasks shown)", "robocoder audit --task arm_reach --task so101_reach --task cartpole_balance", out, code, 9)
    assert all(f.shape == (H, W, 3) and f.std() > 5 for f in frames[:: FPS // 2]), "blank frame"
    assert 10 <= len(frames) / FPS <= 40, len(frames) / FPS
    print(f"duration {len(frames) / FPS:.1f}s")
    return frames


LADDER_ASSETS = ROOT / "scripts" / "ladder_assets"
# real calibration numbers (haiku, 3 trials per task, 5 attempts max); stand-in = haiku as a Claude Code subagent, see README
LADDER_CALIBRATION = {
    "cartpole_swingup": "harness: 0/3 solved",
    "block_push_wall": "stand-in: 2/3 visible, 0/3 held-out",
    "acrobot_swingup": "stand-in: 0/3 solved",
}


def _squeeze(gif: str | None, n: int = 30) -> list[np.ndarray]:
    """Evenly subsample a gif to at most n frames so each clip fits ~3 s at FPS."""
    fr = gif_frames(gif)
    if len(fr) <= n:
        return fr
    idx = np.linspace(0, len(fr) - 1, n).round().astype(int)
    return [fr[i] for i in idx]


def task_ladder(work: Path) -> Frames:
    from robocoder.tasks import ladder, tier_rank

    new = ["cartpole_swingup", "block_push_wall", "acrobot_swingup"]
    checks = {
        "cartpole_swingup": ["grader: cart |x| < 0.8 m the whole time,", "pole |angle| < 0.2 rad for the last 3 s of 14 s,", "force limit 3 N"],
        "block_push_wall": ["grader: block centre within 0.05 m of the goal", "before 20 s; the goal is behind a wall", "with one gap (going around an end is legal)"],
        "acrobot_swingup": ["grader: tip height z >= 1.6 m for 1.0 s", "in a row before 40 s; torque only at the", "elbow, limit 8 N*m, shoulder is passive"],
    }
    frames = card("task ladder: harder built-in tasks", [
        "the 7 older tasks were easy for the agents we ran,",
        "so the leaderboard separated them poorly.",
        "now 10 tasks in 6 tiers (robocoder list):",
        *[f"  {tier_rank(t.difficulty) + 1} {t.name:<18} {t.difficulty}" for t in ladder()],
    ], 5, ACCENT, mono=True, size=14)
    for name in new:
        task = get_task(name)
        ref = run(name, task.reference_path, work, f"{name}_ref", seeds=(0,)).seeds[0]
        bad_src = (LADDER_ASSETS / f"{name}_haiku_fail.py").read_text()
        bad_ctl = write_controller(work, f"{name}_haiku_fail", bad_src)
        bad = None
        for seed in (0, 1, 2):
            r = run(name, bad_ctl, work, f"{name}_bad{seed}", seeds=(seed,)).seeds[0]
            if not r.passed:
                bad = r
                break
        assert ref.passed and bad is not None, name
        frames += card(f"{name}  [{task.difficulty}]", checks[name], 2.5, ACCENT, mono=True, size=16)
        frames += clip(_squeeze(ref.gif), f"{name}: reference controller PASSES", GOOD)
        frames += clip(_squeeze(bad.gif), f"{name}: a haiku controller FAILS ({bad.failure_reason})", BAD)
    frames += card("haiku calibration (claude haiku, 5 attempts)", [
        *[f"{n:<18} {v}" for n, v in LADDER_CALIBRATION.items()],
        "",
        "reference controllers pass >=99% of 250 nominal and",
        "250 held-out seeds. 3 trials only: calibration, not proof.",
    ], 5, GOOD, mono=True, size=14)
    assert all(f.shape == (H, W, 3) and f.std() > 5 for f in frames[:: FPS // 2]), "blank frame"
    assert 10 <= len(frames) / FPS <= 40, len(frames) / FPS
    print(f"duration {len(frames) / FPS:.1f}s")
    return frames


def custom_spec_randomization(work: Path) -> Frames:
    from robocoder.heldout import derive_heldout_seeds
    from robocoder.spec import CustomTaskSpec, compile_task, spec_hash

    raw = {
        "rig": "arm_reach", "goal": "reach", "target": [0.4, 0.0, 0.5], "tolerance": 0.04, "time_limit": 6.0,
        "randomize": {"ranges": {"body_mass_scale": [0.8, 1.2], "actuator_gain_scale": [0.85, 1.15],
                                 "joint_damping_scale": [0.7, 1.3], "sensor_noise_q_std": [0.0, 0.003]}},
    }
    spec = CustomTaskSpec.from_json(json.dumps(raw))
    task = compile_task(spec)
    ref = get_task("arm_reach").reference_path
    salt = "custom-spec-demo"
    seeds = derive_heldout_seeds(task.name, salt, count=3)
    h = spec_hash(spec)
    frames = card(f"Custom spec -> {task.name}", [
        "spec.json (pure JSON, no code):",
        '{ "rig": "arm_reach", "target": [0.4, 0, 0.5],',
        '  "randomize": { "ranges": {',
        '    "body_mass_scale":     [0.8, 1.2],',
        '    "actuator_gain_scale": [0.85, 1.15],',
        '    "joint_damping_scale": [0.7, 1.3],',
        '    "sensor_noise_q_std":  [0, 0.003] } } }',
        "",
        "Validated + bounded; included in the spec hash.",
        f"spec_hash: {h[:12]}...  (name: {task.name})",
    ], 7, ACCENT, mono=True, size=15)
    nom = evaluate(task, ref, [0], work / "nom", render=True).seeds[0]
    assert nom.randomization is None
    nom_cap = (
        f"Visible seed 0 ({'PASS' if nom.passed else 'FAIL'}): exact nominal physics\n"
        "mass x1.00  gain x1.00  damp x1.00  noise 0.0000"
    )
    frames += clip(gif_frames(nom.gif), nom_cap, GOOD if nom.passed else BAD)
    for i, sd in enumerate(seeds):
        r = evaluate(task, ref, [sd], work / f"h{i}", render=True, rand_salt=salt).seeds[0]
        p = r.randomization
        assert p is not None
        cap = (
            f"Held-out {i + 1} ({'PASS' if r.passed else 'FAIL'}): randomized physics (seed {sd})\n"
            f"mass x{p['body_mass_scale']:.2f}  gain x{p['actuator_gain_scale']:.2f}  "
            f"damp x{p['joint_damping_scale']:.2f}  noise {p['sensor_noise_q_std']:.4f}"
        )
        frames += clip(gif_frames(r.gif), cap, GOOD if r.passed else BAD)
    frames += card("Why it matters", [
        "Same semantics as built-in randomize.toml:",
        "  - held-out seeds only; deterministic (task, seed, salt)",
        "  - sampled values recorded in report.json for replay",
        "",
        "Controllers can no longer overfit the exact simulator.",
        "The brief notes physics varies, never the ranges.",
        "",
        "Hardened registry: results/custom_specs/ (atomic, safe).",
        "Supported in suites: robocoder suite with custom_<hash12>.",
    ], 7, GOOD, mono=True, size=15)
    assert all(f.shape == (H, W, 3) and f.std() > 5 for f in frames[:: FPS // 2]), "blank frame"
    assert 10 <= len(frames) / FPS <= 40, len(frames) / FPS
    return frames


def serve_video(work: Path) -> Frames:
    """Real `robocoder serve` subprocess, real Chrome screenshots of the viewer through it, real rejected requests."""
    import http.client
    import time

    env = dict(os.environ, PYTHONPATH=str(ROOT))
    proc = subprocess.Popen([sys.executable, "-m", "robocoder.cli", "serve", "--port", "0"], cwd=ROOT, env=env,
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    try:
        banner = proc.stdout.readline().strip()
        port = int(banner.split("127.0.0.1:")[1].split("/")[0])
        origin = f"http://127.0.0.1:{port}"

        def call(method, path, headers=None, body=None, host=None):
            conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
            conn.putrequest(method, path, skip_host=True, skip_accept_encoding=True)
            conn.putheader("Host", host or f"127.0.0.1:{port}")
            for k, v in (headers or {}).items():
                conn.putheader(k, v)
            conn.putheader("Content-Length", str(len(body or b"")))
            conn.endheaders(body)
            r = conn.getresponse()
            data = r.read()
            conn.close()
            return r.status, data

        csrf = json.loads(call("GET", "/api/session")[1])["csrf"]
        good = {"Origin": origin, "Content-Type": "application/json", "X-CSRF-Token": csrf}
        probes = [
            ("GET /web/index.html", call("GET", "/web/index.html")[0], "viewer"),
            ("GET Host: evil.example", call("GET", "/web/index.html", host="evil.example")[0], "DNS rebinding"),
            ("POST Origin: evil.example", call("POST", "/api/runs", {**good, "Origin": "http://evil.example"}, b"{}")[0], "cross-origin"),
            ("POST without CSRF token", call("POST", "/api/runs", {k: v for k, v in good.items() if k != "X-CSRF-Token"}, b"{}")[0], "CSRF"),
            ("POST text/plain", call("POST", "/api/runs", {**good, "Content-Type": "text/plain"}, b"{}")[0], "not JSON"),
            ("POST body 70 KiB", call("POST", "/api/runs", good, b"x" * 70000)[0], "body cap"),
            ("GET /.robocoder/heldout_salt", call("GET", "/.robocoder/heldout_salt")[0], "not allowlisted"),
            ("GET /web/../.git/config", call("GET", "/web/../.git/config")[0], "traversal"),
            ("POST all guards pass", call("POST", "/api/runs", good, b"{}")[0], "run flow is step 3"),
        ]
        shots = work / "shots"
        shots.mkdir()
        r = subprocess.run(["node", "record-serve.mjs", origin, str(shots)], cwd=ROOT / "web", capture_output=True, text=True, env=dict(os.environ, PW_PORT="0"))
        if r.returncode:
            raise RuntimeError(r.stderr[-800:])
        time.sleep(0.3)
    finally:
        proc.terminate()
        log = proc.stderr.read()
        proc.wait(timeout=10)

    def shot(name: str, caption: str, color, seconds: float) -> Frames:
        img = Image.new("RGB", (W, H), BG)
        img.paste(Image.open(shots / name).convert("RGB").resize((562, 316), Image.LANCZOS), (39, 0))
        d = ImageDraw.Draw(img)
        d.text((12, H - 36), caption, fill=color, font=font(14))
        return [np.asarray(img)] * round(seconds * FPS)

    frames = card("robocoder serve: local and guarded", [
        "One local server for the web viewer and, in the next",
        "steps, the run API. Any web page you visit could try to",
        "call a server on 127.0.0.1 (cross-site POST, DNS",
        "rebinding), so every request is checked.",
        "",
        "Real run below: real server, real Chrome.",
    ], 4)
    frames += _term_card("1. Start it (loopback only)", "$ robocoder serve --port 0", banner, None, 3)
    frames += shot("viewer_leaderboard.png", f"Viewer loaded through serve at 127.0.0.1:{port}", GOOD, 3.5)
    frames += shot("viewer_run.png", "Same data, CSP active, zero console errors (tested)", GOOD, 3.5)
    rows = "\n".join(f"{status}  {name:<30} {why}" for name, status, why in probes)
    frames += _term_card("2. Guards, real responses", "code  request                        guard", rows, None, 8)
    frames += shot("evil.png", "A page on another origin: browser blocks it", BAD, 4)
    served = "\n".join(log.splitlines()[-9:])
    frames += _term_card("3. Server log: method, path, status only", "(stderr of robocoder serve, last lines)", served, None, 4)
    frames += card("What this step ships", [
        "127.0.0.1 only; Host allowlist; Origin + JSON + CSRF",
        "token on POST; strict CSP; 64 KiB body cap; static",
        "allowlist (no .git, no heldout salt); 192-bit run ids;",
        "cancel/estop threaded through solve().",
        "",
        "Not yet: the run flow itself (step 3).",
    ], 4.5, GOOD)
    return frames


def failure_feedback(work: Path) -> Frames:
    """A real failing cartpole attempt, then the real diagnostics text the agent now gets in FEEDBACK.md."""
    from robocoder.diagnostics import diagnostics_markdown

    ctrl = write_controller(
        work, "bangbang", "def control(obs, t):\n    return [1000.0 if obs['pole_angle'] > 0 else -1000.0]\n"
    )
    rep = run("cartpole_balance", ctrl, work, "bad")
    seed = rep.seeds[0]
    diag = seed.diagnostics
    if seed.passed or not diag:
        raise RuntimeError("failure_feedback needs a failing attempt with diagnostics")
    lines = diagnostics_markdown(diag)
    first = lines[0]
    sig_end = next(i for i, l in enumerate(lines) if l.startswith("Actuator clipping"))
    signals, clipping = lines[1:sig_end], lines[sig_end]
    frames = card("Failure feedback", [
        "The agent now sees WHEN and HOW a controller failed,",
        "not just a bare failure label.",
        "",
        "Every failed attempt's FEEDBACK.md gets:",
        "  1. the first failure event, with state values",
        "  2. a min / max / final signal summary",
        "  3. an actuator clipping report",
        "",
        "Debug from evidence, not guesses.",
    ], 5, ACCENT, size=17)
    frames += clip(gif_frames(seed.gif), f"Bang-bang controller: pole falls at t={diag['first_failure']['t']:.2f} s", BAD, dup=2)
    frames += card("1. First failure event", [*wrap(first, 70), "", "-> the exact step and sim time the run broke,",
        "   plus the state and last command at that moment."], 6, BAD, mono=True, size=13)
    frames += card("2. Signal summary", [*signals, "", "-> min / max / final of the graded quantities",
        "   and of every actuator command u[j]."], 6, ACCENT, mono=True, size=13)
    frames += card("3. Actuator clipping report", [*wrap(clipping, 70), "", "-> 100% of steps pinned at the limit:",
        "   the controller never used the range between."], 6, BAD, mono=True, size=13)
    frames += card("Bounded and deterministic", [
        "At most 16 signals and 8 actuators are reported.",
        "Same attempt -> same text (tested).",
        "",
        "Stored in SeedResult.diagnostics (round-trips in the report) and",
        "shown in FEEDBACK.md for the next attempt.",
    ], 5, GOOD, size=17)
    return frames


def scoring_integrity(work: Path) -> Frames:
    """Real local runs (reference controller copied by a scripted harness agent, plus the zero-action baseline) into a
    temp results dir with a temp salt; nothing here is committed or presented as a leaderboard result."""
    import gzip
    import shutil

    from robocoder import chain as ch
    from robocoder import heldout as ho
    from robocoder.agents import ScriptedAgent
    from robocoder.audit import run_audit
    from robocoder.integrity import conditions
    from robocoder.leaderboard import load_results, ranking_table
    from robocoder.loop import solve

    class RefAgent:
        name, model, jail = "scripted", "reference", "auto"

        def __init__(self, task):
            self.task = task

        def write_controller(self, workdir, prompt):
            from robocoder.agents.base import AgentCallResult

            shutil.copy(self.task.reference_path, workdir / "controller.py")
            (workdir / "agent.log").write_text("reference controller copied\n")
            return AgentCallResult(True, 0.0, workdir / "agent.log")

    task = get_task("arm_reach")
    res = work / "results"
    saved_env = {k: os.environ.get(k) for k in ("ROBOCODER_HELDOUT_SALT", "ROBOCODER_HELDOUT_REPORTS_DIR", "ROBOCODER_HELDOUT_ROUND")}
    saved_salt_path = ho.DEFAULT_SALT_PATH
    ho.DEFAULT_SALT_PATH = work / "no_heldout_salt"
    os.environ["ROBOCODER_HELDOUT_REPORTS_DIR"] = str(work / "private")
    os.environ["ROBOCODER_HELDOUT_SALT"] = "video-demo-salt-not-a-real-round"
    os.environ.pop("ROBOCODER_HELDOUT_ROUND", None)
    try:
        for i in range(5):
            solve(task, RefAgent(task), 2, work / "runs" / f"ref_{i}", res, render=False, trial=i)
            solve(task, ScriptedAgent(), 2, work / "runs" / f"zero_{i}", res, render=False, trial=i)
        os.environ.pop("ROBOCODER_HELDOUT_SALT", None)
        solve(task, RefAgent(task), 2, work / "runs" / "ref_pd", res, render=False, trial=9)  # public-dev: no salt
    finally:
        ho.DEFAULT_SALT_PATH = saved_salt_path
        for k, v in saved_env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v

    runs = load_results(res)
    rows = run_audit()
    audit_ok = bool(rows) and all(r.ok for r in rows)
    conds = conditions(runs, audit_ok, f"{sum(r.ok for r in rows)}/{len(rows)} audit controllers ok")

    frames = card("Scoring integrity gate", [
        "Until every check holds, the leaderboard says 'preview'",
        "and lists exactly which conditions are unmet.",
        "",
        "Why: keeps tentative or unverified scores from being",
        "mistaken for a final benchmark.",
        "",
        "Demo: real local runs on arm_reach (temp salt + results).",
    ], 4.5, ACCENT, size=17)

    banner_lines: list[str] = []
    for c in conds:
        banner_lines += wrap(f"{'met  ' if c.met else 'UNMET'} {c.label}", 76)
    banner_lines += [
        "",
        *wrap("salted: " + next((c.detail for c in conds if c.id == "salted"), ""), 76),
        *wrap("verify: " + next((c.detail for c in conds if c.id == "verify"), ""), 76),
        "",
        "Why: unmet checks are computed from real data, never hidden.",
    ]
    frames += card("Preview banner (computed from the data)", banner_lines, 7.0, BAD, mono=True, size=12)

    ref = next(r for r in runs if r.heldout_mode == "salted" and r.model == "reference")
    pv = ref.provenance
    assert pv is not None and ref.chain is not None
    frames += card("Provenance recorded on every result row", [
        f"model          {pv.model} ({pv.model_source})",
        f"cli            {pv.cli_name} {pv.cli_version}",
        f"max_attempts   {pv.max_attempts}",
        f"token budget   {pv.token_budget}   cost budget {pv.cost_budget_usd}",
        f"harness        {str(pv.harness_git_sha)[:12]}  dirty={pv.harness_dirty}",
        f"python         {pv.python_version}",
        f"heldout_mode   {ref.heldout_mode}",
        f"chain head     {ref.chain['head'][:24]}...",
        "",
        "Why: ties each score to the exact model, CLI, and budget.",
    ], 5.5, ACCENT, mono=True, size=14)

    header, body = ranking_table(runs)
    pd = next(r for r in runs if r.heldout_mode != "salted")
    rank_lines = [
        line
        for r in body
        for line in (
            f"#{r[0]} {r[1]}: pass {r[4]}",
            f"    score {r[5]} | {r[3]} trials/task | {r[6]}",
        )
    ]
    rank_lines += [
        "",
        f"Excluded: 1 run with heldout_mode={pd.heldout_mode}.",
        "Wilson 95% pass CI; k < 5 trials stays 'preview'.",
        "",
        "Why: public-dev seeds are guessable; CIs show uncertainty.",
    ]
    frames += card("CI ranking (eligible rows only)", rank_lines, 6.0, GOOD, mono=True, size=13)

    bundle = json.loads(gzip.decompress((res / ref.chain["attempts"][0]["replay_file"]).read_bytes()))
    actions = bundle["seeds"]["0"]["replay"]["actions"]
    frames += clip(
        _resim_frames(task, 0, actions, work, "si_clip"),
        "Replayed from stored bundle: seed 0, logged actions only.",
        ACCENT,
        dup=1,
    )

    problems = ch.verify_chain(ref, res)
    assert not problems, problems
    frames += card("verify_chain: intact replay bundle", [
        f"problems:     none",
        f"attempts:     {len(ref.chain['attempts'])}",
        f"chain head:   {ref.chain['head'][:24]}...",
        f"replay file:  {ref.chain['attempts'][0]['replay_file']}",
        "",
        "Visible seeds replay; held-out seeds store hashes only.",
        "Why: proves controller, report, and replay match the row.",
    ], 4.5, GOOD, mono=True, size=14)

    bad = work / "tampered"
    shutil.copytree(res, bad)
    f = bad / ref.chain["attempts"][0]["replay_file"]
    raw = bytearray(f.read_bytes())
    raw[-1] ^= 0x01
    f.write_bytes(bytes(raw))
    tp = ch.verify_chain(ref, bad)
    assert tp, "expected verify_chain to fail after 1-byte flip"
    frames += card("verify_chain: after flipping 1 byte", [
        f"flipped 1 byte in {ref.chain['attempts'][0]['replay_file']}",
        "",
        *wrap("problems: " + "; ".join(tp), 62),
        "",
        "Why: any post-hoc edit to a replay breaks the hash chain",
        "and disqualifies the row.",
    ], 5.0, BAD, mono=True, size=14)

    assert all(f.shape == (H, W, 3) and f.std() > 5 for f in frames[:: FPS // 2]), "blank frame"
    assert 10 <= len(frames) / FPS <= 40, len(frames) / FPS
    return frames


def verify_cert(work: Path) -> Frames:
    """Real local run into a temp results dir, then the real `robocoder verify` CLI on it: VERIFIED, and MISMATCH after a
    1-byte edit of the replay and after editing the stored score. Nothing here is a leaderboard result."""
    import shutil

    from robocoder.agents.base import AgentCallResult
    from robocoder.loop import solve

    class RefAgent:
        name, model, jail = "scripted", "reference", "auto"

        def __init__(self, task):
            self.task = task

        def write_controller(self, workdir, prompt):
            shutil.copy(self.task.reference_path, workdir / "controller.py")
            (workdir / "agent.log").write_text("reference controller copied\n")
            return AgentCallResult(True, 0.0, workdir / "agent.log")

    task = get_task("arm_reach")
    res = work / "results"
    run_result = solve(task, RefAgent(task), 1, work / "runs", res, render=False)
    row = next(p for p in res.glob("*.json") if p.name != "index.json")
    rep = run("arm_reach", task.reference_path, work, "ref")
    frames = card("robocoder verify", [
        "A leaderboard row is a score certificate:",
        "controller + episode reports + replay files, hash-chained.",
        "`robocoder verify <result.json|run_id>` re-checks the",
        "chain, then RE-RUNS the stored controller on its stored",
        "seeds and compares pass/fail and trajectory hashes.",
        "",
        "Why: a score you can re-derive does not need trust.",
    ], 5.0)
    frames += clip(gif_frames(rep.seeds[0].gif)[::2], "stored controller, stored seed 0: re-simulated (arm_reach)", GOOD)
    out, code = _cli("verify", str(row), "--results-dir", str(res))
    frames += _term_card("1. untouched row", f"robocoder verify {row.name[:34]}", out, code, 6.0)
    assert code == 0 and "VERIFIED" in out, out
    bad = work / "bad"
    shutil.copytree(res, bad)
    data = json.loads((bad / row.name).read_text())
    data["score"] = 0.01
    (bad / row.name).write_text(json.dumps(data))
    out, code = _cli("verify", str(bad / row.name), "--results-dir", str(bad))
    frames += _term_card("2. someone edits the stored score", f"robocoder verify {row.name[:34]}", out, code, 6.0)
    assert code == 2 and "MISMATCH" in out, out
    bad2 = work / "bad2"
    shutil.copytree(res, bad2)
    f = bad2 / run_result.chain["attempts"][0]["replay_file"]
    raw = bytearray(f.read_bytes())
    raw[-1] ^= 0x01
    f.write_bytes(bytes(raw))
    out, code = _cli("verify", str(bad2 / row.name), "--results-dir", str(bad2))
    frames += _term_card("3. one byte flipped in the replay", f"robocoder verify {row.name[:34]}", out, code, 6.0)
    assert code == 2, out
    frames += card("Gate: verify condition", [
        "`robocoder leaderboard` runs verify on every published",
        "row and writes the result to results/gate.json.",
        "The 'verify' condition is met only if all of them pass,",
        "so the preview label stays until every score re-derives.",
    ], 5.0, GOOD)
    assert all(fr.shape == (H, W, 3) and fr.std() > 5 for fr in frames[:: FPS // 2]), "blank frame"
    assert 10 <= len(frames) / FPS <= 40, len(frames) / FPS
    return frames


def regrade_verify(work: Path) -> Frames:
    """Real run + real verify before and after a regrade, then two real tamper attempts. The 'task rules changed' step is
    simulated by patching task_hash (said so on screen); regrade/verify run in-process because a subprocess cannot see it."""
    import io
    import shutil
    from dataclasses import replace

    from robocoder import regrade as RG, taskversion
    from robocoder.agents.base import AgentCallResult
    from robocoder.loop import solve
    from robocoder.types import RunResult
    from robocoder.verify import verify_result

    class RefAgent:
        name, model, jail = "scripted", "reference", "auto"

        def __init__(self, task):
            self.task = task

        def write_controller(self, workdir, prompt):
            shutil.copy(self.task.reference_path, workdir / "controller.py")
            (workdir / "agent.log").write_text("reference controller copied\n")
            return AgentCallResult(True, 0.0, workdir / "agent.log")

    def verdict(run: RunResult, res: Path) -> tuple[str, int, list[str]]:
        r = verify_result(run, res)
        lines = [f"{r.status}  ({r.seeds_replayed} seeds re-run)"] + [f"problem: {p}" for p in r.problems[:2]]
        return "\n".join(wrap(ln, 70)[0] if len(ln) <= 70 else ln[:69] + "~" for ln in lines), 0 if r.ok else 2, r.notes

    task = get_task("cartpole_balance")
    res = work / "results"
    solve(task, RefAgent(task), 1, work / "runs", res, render=False)
    row = next(p for p in res.glob("*.json") if p.name != "index.json")
    rep = run("cartpole_balance", task.reference_path, work, "ref")
    frames = card("robocoder regrade keeps certificates valid", [
        "Task rules change -> `robocoder regrade` rescores saved",
        "controllers. That used to break the hash chain: every",
        "regraded row read MISMATCH under `robocoder verify`.",
        "",
        "Now the old verdict is kept in a sealed regrades[] entry",
        "and verify understands it. Forgeries still fail.",
    ], 4.0)
    frames += clip(gif_frames(rep.seeds[0].gif)[::2], "stored controller, real MuJoCo episode (cartpole_balance)", GOOD, dup=2)
    out, code, _ = verdict(RunResult.from_json(row.read_text()), res)
    frames += _term_card("1. verify BEFORE regrade", f"robocoder verify {row.name[:34]}", out, code, 4.0)
    assert code == 0, out
    real = taskversion.task_hash
    fake = lambda t: real(t) + "-v2"  # noqa: E731
    RG.task_hash, taskversion.task_hash = fake, fake
    try:
        buf = io.StringIO()
        RG.regrade_results(res, out=buf)
        new = RunResult.from_json(row.read_text())
        e = new.regrades[0]
        lines = [ln for ln in buf.getvalue().splitlines() if "Summary" in ln or "->" in ln]
        frames += _term_card("2. task rules change (simulated: task_hash patched)", "robocoder regrade --all", "\n".join(lines), None, 4.0)
        short = lambda h: (h or "none")[-12:]  # noqa: E731  (tail: the simulated rule change differs at the end)
        frames += _term_card("   the sealed regrade entry (real JSON)", f"{row.name[:34]} -> regrades[0]", "\n".join([
            f"previous.task_hash {short(e['previous']['task_hash'])}",
            f"new.task_hash      {short(e['new']['task_hash'])}",
            f"prev_result_sha256 {short(e['prev_result_sha256'])}",
            f"result_sha256      {short(e['result_sha256'])}",
            f"entry_sha256       {short(e['entry_sha256'])}",
            f"chain.origin_result_sha256 {short(new.chain['origin_result_sha256'])}",
        ]), None, 5.0)
        out, code, notes = verdict(new, res)
        frames += _term_card("3. verify AFTER regrade (in-process, same patch)", "verify_result(regraded row)", out + "\n" + "regraded 1x: re-ran last controller under new task", code, 5.0)
        assert code == 0, out
        out, code, _ = verdict(replace(new, score=0.5, solved=not new.solved), res)
        frames += _term_card("4. hand-edited score, no regrade entry", "verify_result(edited row)", out, code, 5.0)
        assert code == 2, out
        forged_entry = {**e, "new": {**e["new"], "score": 1.0}, "message": "trust me"}
        out, code, _ = verdict(replace(new, regrades=[forged_entry]), res)
        frames += _term_card("5. forged regrade entry", "verify_result(forged entry)", out, code, 5.0)
        assert code == 2, out
    finally:
        RG.task_hash, taskversion.task_hash = real, real
    frames += card("Why it matters", [
        "VERIFIED after a genuine regrade.",
        "MISMATCH for hand edits and forged entries.",
        "",
        "Tamper-evident hash chain + replay that re-derives",
        "solved / score / held-out from the stored controller,",
        "so rescoring under new rules keeps the audit trail.",
    ], 3.0, GOOD)
    assert all(fr.shape == (H, W, 3) and fr.std() > 5 for fr in frames[:: FPS // 2]), "blank frame"
    assert 10 <= len(frames) / FPS <= 40, len(frames) / FPS
    return frames


def serve_run_flow(work: Path) -> Frames:
    """In-process `robocoder serve` run flow: POST /api/runs, 429 concurrency guard, SSE stream, MuJoCo footage, canary audit, cancel."""
    import gzip
    import http.client
    import threading
    import time

    from robocoder.serve import make_server

    demo_key = "sk-ant-DEMO-NOT-A-REAL-KEY"
    ref_code = (ROOT / "robocoder" / "tasks" / "cartpole_balance" / "reference_controller.py").read_text()
    srv_root = work / "srv_root"
    srv_root.mkdir()
    (srv_root / "web").symlink_to(ROOT / "web")

    gate = threading.Event()
    started = threading.Event()
    seen_keys: list[str] = []

    def fake_transport(url: str, headers: dict, body: bytes, timeout: float) -> tuple[int, bytes]:
        seen_keys.append(headers.get("x-api-key", ""))
        started.set()
        gate.wait(30)
        reply = {
            "content": [{"type": "text", "text": f"```python\n{ref_code}```"}],
            "usage": {"input_tokens": 120, "output_tokens": 45},
        }
        return 200, json.dumps(reply).encode()

    srv = make_server(root=srv_root, port=0, transport=fake_transport)
    port = srv.server_address[1]
    origin = f"http://127.0.0.1:{port}"
    srv_thread = threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True)
    srv_thread.start()

    def call(method: str, path: str, headers: dict[str, str] | None = None, body: bytes | None = None) -> tuple[int, bytes]:
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=60)
        conn.putrequest(method, path, skip_host=True, skip_accept_encoding=True)
        conn.putheader("Host", f"127.0.0.1:{port}")
        for k, v in (headers or {}).items():
            conn.putheader(k, v)
        if body is not None:
            conn.putheader("Content-Length", str(len(body)))
        conn.endheaders(body)
        resp = conn.getresponse()
        data = resp.read()
        conn.close()
        return resp.status, data

    def read_sse(run_id: str) -> tuple[str, list[tuple[int, str, dict]]]:
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=60)
        conn.request("GET", f"/api/runs/{run_id}/events", headers={"Host": f"127.0.0.1:{port}"})
        resp = conn.getresponse()
        assert resp.status == 200 and resp.getheader("Content-Type") == "text/event-stream"
        raw = resp.read().decode("utf-8")
        conn.close()
        events: list[tuple[int, str, dict]] = []
        for block in raw.split("\n\n"):
            kv = dict(ln.split(": ", 1) for ln in block.splitlines() if ": " in ln and not ln.startswith(":"))
            if "id" in kv:
                events.append((int(kv["id"]), kv["event"], json.loads(kv["data"])))
        return raw, events

    def wait_done(run_id: str, timeout: float = 60.0) -> dict:
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            st, raw = call("GET", f"/api/runs/{run_id}")
            assert st == 200
            snap = json.loads(raw)
            if snap["status"] != "running":
                return snap
            time.sleep(0.05)
        raise RuntimeError(f"run {run_id} did not finish")

    try:
        sess_st, sess_raw = call("GET", "/api/session")
        assert sess_st == 200
        csrf = json.loads(sess_raw)["csrf"]
        post_h = {"Origin": origin, "Content-Type": "application/json", "X-CSRF-Token": csrf}
        run_body = {"task_id": "cartpole_balance", "provider": "anthropic", "model": "claude-demo-1", "max_attempts": 2}

        # 1. Start run 1; hold fake transport on gate so a second POST gets 429.
        st1, d1_raw = call("POST", "/api/runs", {**post_h, "X-Api-Key": demo_key}, json.dumps(run_body).encode())
        assert st1 == 202, (st1, d1_raw)
        d1 = json.loads(d1_raw)
        run1_id = d1["run_id"]
        assert started.wait(10), "transport did not start"

        st_429, d_429_raw = call("POST", "/api/runs", {**post_h, "X-Api-Key": demo_key}, json.dumps(run_body).encode())
        d_429 = json.loads(d_429_raw)
        assert st_429 == 429 and d_429 == {"error": "another run is active"}, (st_429, d_429)
        active_sess = json.loads(call("GET", "/api/session")[1])
        assert active_sess["active_run_id"] == run1_id

        # Release transport and stream real SSE frames until run_finished.
        gate.set()
        sse_raw, sse_events = read_sse(run1_id)
        snap1 = wait_done(run1_id)
        assert snap1["status"] == "finished" and snap1["summary"]["solved"] is True, snap1
        assert seen_keys and seen_keys[0] == demo_key
        ev_names = [e[1] for e in sse_events]
        for want in ("run_started", "attempt_started", "agent_done", "eval_done", "attempt_finished", "run_finished"):
            assert want in ev_names, (want, ev_names)

        # 2. Real canary grep over temp root (without following web/ symlink) + captured SSE text.
        n_files = 0
        canary_hits = 0
        needles = (demo_key.encode(), b"DEMO-NOT-A-REAL-KEY")
        for dirpath, _, filenames in os.walk(srv_root, followlinks=False):
            for fn in filenames:
                p = Path(dirpath) / fn
                if p.is_symlink() or not p.is_file():
                    continue
                n_files += 1
                data = p.read_bytes()
                if any(nd in data for nd in needles):
                    canary_hits += 1
                if p.suffix == ".gz":
                    try:
                        raw_gz = gzip.decompress(data)
                        if any(nd in raw_gz for nd in needles):
                            canary_hits += 1
                    except OSError:
                        pass
        sse_hits = int(demo_key in sse_raw or "DEMO-NOT-A-REAL-KEY" in sse_raw)
        assert canary_hits == 0 and sse_hits == 0 and n_files > 0 and len(sse_events) > 0

        # 3. Cancel flow: block transport on gate, POST cancel with X-Cancel-Token, verify status == "cancelled".
        gate.clear()
        started.clear()
        st2, d2_raw = call("POST", "/api/runs", {**post_h, "X-Api-Key": demo_key}, json.dumps({**run_body, "max_attempts": 5}).encode())
        assert st2 == 202, (st2, d2_raw)
        d2 = json.loads(d2_raw)
        run2_id, cancel_tok = d2["run_id"], d2["cancel_token"]
        assert started.wait(10), "second run did not start"

        st_no_tok, _ = call("POST", f"/api/runs/{run2_id}/cancel", post_h, b"{}")
        assert st_no_tok == 403
        st_cancel, _ = call("POST", f"/api/runs/{run2_id}/cancel", {**post_h, "X-Cancel-Token": cancel_tok}, b"{}")
        assert st_cancel == 204
        gate.set()
        snap2 = wait_done(run2_id)
        assert snap2["status"] == "cancelled" and snap2["summary"]["stopped_reason"] == "cancelled", snap2
    finally:
        gate.set()
        srv.shutdown()
        srv.server_close()
        srv_thread.join(timeout=5)

    # Render the solved cartpole episode using the controller saved by run 1.
    ctrl_files = list((srv_root / ".robocoder" / "playground_runs" / run1_id / "results" / "controllers").glob("*.py"))
    assert ctrl_files, "expected solved controller from run 1"
    rep = run("cartpole_balance", ctrl_files[0], work, "srf_clip", seeds=(0,), render=True)
    assert rep.passed and rep.seeds[0].passed
    s0 = rep.seeds[0]
    mj_frames = _squeeze(s0.gif, 45)

    # --- Assemble frames ---
    frames = card(
        "robocoder serve: run an agent from the browser API",
        [
            "POST /api/runs runs solve() live from the local web API.",
            "",
            "Why it matters:",
            "  - API key only in X-Api-Key: never hits disk or logs",
            "  - One run at a time: a second start gets HTTP 429",
            "  - Stop button really stops the sim via solve()'s estop",
            "",
            "Everything below is live from an in-process server + MuJoCo.",
        ],
        4.5,
        ACCENT,
        size=17,
        title_size=22,
    )

    start_out = "\n".join([
        f"GET  /api/session  -> {sess_st}  csrf={csrf[:12]}...",
        f"POST /api/runs     -> {st1}  X-Api-Key: {demo_key}",
        f"  body:   task_id=cartpole_balance  provider=anthropic",
        f"  run_id: {run1_id[:28]}...",
        f"  cancel: {d1['cancel_token'][:28]}...",
        "",
        "# Second POST while run 1 is still active:",
        f"POST /api/runs     -> {st_429}  {json.dumps(d_429)}",
        f"GET  /api/session  -> active_run_id={active_sess['active_run_id'][:20]}...",
    ])
    frames += _term_card(
        "1. Real run + one-at-a-time 429 guard",
        f"in-process make_server(port=0) at {origin}",
        start_out,
        None,
        5.5,
    )

    sse_lines: list[str] = []
    for eid, ev_name, payload in sse_events:
        body_dict = {k: v for k, v in payload.items() if k != "type"}
        compact = json.dumps(body_dict, separators=(",", ":"))
        prefix = f"id:{eid} {ev_name:<16} "
        avail = 71 - len(prefix)
        sse_lines.append(prefix + (compact if len(compact) <= avail else compact[: avail - 3] + "..."))
    sse_lines += [
        "",
        f"GET /api/runs/{run1_id[:12]}... -> status={snap1['status']}  solved={snap1['summary']['solved']}",
        "Clients can reconnect and resume via Last-Event-ID.",
    ]
    frames += _term_card(
        "2. Real SSE stream (GET /api/runs/<id>/events)",
        f"GET /api/runs/{run1_id[:16]}.../events  -> 200 text/event-stream",
        "\n".join(sse_lines),
        None,
        7.0,
    )

    frames += clip(
        mj_frames,
        f"Solved cartpole_balance (seed 0: PASS, {s0.sim_time:.0f} s)\nController produced by the live POST /api/runs loop",
        GOOD,
        dup=1,
    )

    frames += card(
        "3. Canary audit: demo key never touches disk or SSE",
        [
            f"Demo key sent:   {demo_key}",
            "Provider header: x-api-key received by transport (verified)",
            "",
            f"Temp root walk:  {n_files} files (incl. .gz replay bundles)",
            f"SSE text scan:   {len(sse_events)} SSE frames ({len(sse_raw)} bytes)",
            "",
            f"Grep result:     0 matches in {n_files} files + {len(sse_events)} SSE frames",
            "",
            "Session-only: key lives only on HttpLlmAgent in RAM;",
            "events, logs, errors, and saved files are redacted.",
        ],
        5.5,
        GOOD,
        mono=True,
        size=13,
        title_size=21,
    )

    # 4. Cancel card with real pretty-printed snapshot JSON (fitted cleanly inside 640x360).
    img = Image.new("RGB", (W, H), BG)
    d = ImageDraw.Draw(img)
    d.text((24, 14), "4. Cancel via X-Cancel-Token (real snapshot)", fill=BAD, font=font(22))
    f_mono = font(12, True)
    cancel_lines: list[tuple[str, tuple[int, int, int]]] = [
        (f"POST /api/runs/{run2_id[:12]}.../cancel (no token) -> {st_no_tok}", BAD),
        (f"POST /api/runs/{run2_id[:12]}.../cancel (token)    -> {st_cancel}", GOOD),
        *[(ln, GOOD if '"cancelled"' in ln else FG) for ln in json.dumps(snap2, indent=2).splitlines()],
    ]
    y = 48
    for text, col in cancel_lines:
        d.text((24, y), text, fill=col, font=f_mono)
        y += 16
    frames += [np.asarray(img)] * round(6.5 * FPS)

    assert all(f.shape == (H, W, 3) and f.std() > 5 for f in frames[:: FPS // 2]), "blank frame"
    assert 10 <= len(frames) / FPS <= 40, len(frames) / FPS
    print(f"duration {len(frames) / FPS:.1f}s")
    return frames


def viewer_chain_verify(work: Path) -> Frames:
    """Real episode viewer in Chrome verifying hash chains + per-seed diagnostics, plus real MuJoCo failure clip."""
    fx_index = ROOT / "web" / "fixtures" / "chainfx" / "index.json"
    run_id = json.loads(fx_index.read_text())[0]["run_id"]
    port = 4405
    origin = f"http://localhost:{port}"

    capture_js = work / "capture_viewer_chain.mjs"
    capture_js.write_text(
        'import { createRequire } from "node:module";\n'
        'import { mkdirSync } from "node:fs";\n'
        'import { join, resolve } from "node:path";\n'
        'const [origin, outdir, runId, webDir] = process.argv.slice(2);\n'
        'const require = createRequire(resolve(webDir, "package.json"));\n'
        'const { chromium } = require("@playwright/test");\n'
        'mkdirSync(outdir, { recursive: true });\n'
        'const browser = await chromium.launch({ channel: "chrome" });\n'
        'try {\n'
        '  const ctx = await browser.newContext({ viewport: { width: 760, height: 380 }, deviceScaleFactor: 2 });\n'
        '  const page = await ctx.newPage();\n'
        '  const urlFor = (dir) => `${origin}/web/index.html?data=${encodeURIComponent(`/web/fixtures/${dir}/index.json`)}#/run/${encodeURIComponent(runId)}`;\n'
        '\n'
        '  // 1. Valid chain fixture (chainfx): green badge + Diagnostics panel\n'
        '  await page.goto(urlFor("chainfx"));\n'
        '  await page.locator(\'#chain-badge[data-status="verified"]\').waitFor();\n'
        '  await page.locator("#diagnostics").waitFor();\n'
        '  const badgeOk = await page.locator("#chain-badge").innerText();\n'
        '  const diagTxt = await page.locator("#diagnostics").innerText();\n'
        '  if (!badgeOk.includes("chain verified")) throw new Error("unexpected ok badge: " + badgeOk);\n'
        '  if (!diagTxt.includes("First failure: step 21, t=0.42 s, pole_fell")) throw new Error("missing first failure: " + diagTxt);\n'
        '  await page.evaluate(() => window.scrollTo(0, 0));\n'
        '  await page.screenshot({ path: join(outdir, "chainfx_top.png") });\n'
        '\n'
        '  // Diagnostics panel shot (fit First failure + full Signal table + Actuator clipping cleanly)\n'
        '  await page.setViewportSize({ width: 840, height: 420 });\n'
        '  await page.evaluate(() => {\n'
        '    const el = document.querySelector("#diagnostics");\n'
        '    window.scrollTo(0, el.getBoundingClientRect().top + window.scrollY - 8);\n'
        '  });\n'
        '  await page.screenshot({ path: join(outdir, "chainfx_diag.png") });\n'
        '\n'
        '  // 2. Tampered fixture (chainbad): red badge + exact problems + withheld diagnostics\n'
        '  await page.setViewportSize({ width: 850, height: 425 });\n'
        '  await page.goto(urlFor("chainbad"));\n'
        '  await page.locator(\'#chain-badge[data-status="broken"]\').waitFor();\n'
        '  await page.locator("#chain-problems").waitFor();\n'
        '  const probs = await page.locator("#chain-problems").innerText();\n'
        '  if (!probs.includes("attempt 2: replay file sha256 mismatch") || !probs.includes("attempt 3: controller code does not match controller_sha256")) {\n'
        '    throw new Error("unexpected problems: " + probs);\n'
        '  }\n'
        '  await page.evaluate(() => window.scrollTo(0, 0));\n'
        '  await page.screenshot({ path: join(outdir, "chainbad_top.png") });\n'
        '\n'
        '  await page.setViewportSize({ width: 760, height: 380 });\n'
        '  await page.locator(\'button[data-attempt="2"]\').click();\n'
        '  await page.locator("#diagnostics-note").waitFor();\n'
        '  await page.evaluate(() => {\n'
        '    const el = document.querySelector(".viewer");\n'
        '    window.scrollTo(0, el.getBoundingClientRect().top + window.scrollY - 24);\n'
        '  });\n'
        '  await page.screenshot({ path: join(outdir, "chainbad_att2.png") });\n'
        '} finally {\n'
        '  await browser.close();\n'
        '}\n'
    )

    shots = work / "shots"
    shots.mkdir()
    srv = subprocess.Popen(
        ["node", "server.mjs"],
        cwd=ROOT / "web",
        env=dict(os.environ, PORT=str(port)),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        banner = srv.stdout.readline().strip()
        assert str(port) in banner, f"server failed to start on {port}: {banner} {srv.stderr.read()}"
        res = subprocess.run(
            ["node", str(capture_js), origin, str(shots), run_id, str(ROOT / "web")],
            capture_output=True,
            text=True,
        )
        if res.returncode:
            raise RuntimeError(f"Playwright capture failed:\n{res.stdout}\n{res.stderr[-1200:]}")
    finally:
        srv.terminate()
        try:
            srv.wait(timeout=5)
        except subprocess.TimeoutExpired:
            srv.kill()
            srv.wait(timeout=5)

    # Real MuJoCo render of the exact failing cartpole_balance seed 0 zero controller (step 21, t=0.42 s)
    task = get_task("cartpole_balance")
    rep = run(task.name, zero_controller(work, task.action_dim), work, "vcv_zero", seeds=(0,), render=True)
    s0 = rep.seeds[0]
    assert not s0.passed and s0.failure_reason == "pole_fell", s0
    mj_imgs = gif_frames(s0.gif)
    assert len(mj_imgs) >= 10, len(mj_imgs)

    def check_fit(text: str, fnt: ImageFont.ImageFont, x: int = 24) -> None:
        bbox = ImageDraw.Draw(Image.new("RGB", (W, H), BG)).textbbox((x, 0), text, font=fnt)
        assert bbox[2] <= W - 12, f"text overflows frame ({bbox[2]} > {W - 12}): {text!r}"

    def shot_frames(name: str, caption: str, color, seconds: float) -> Frames:
        fnt = font(18)
        check_fit(caption, fnt, x=16)
        bar_h = 40
        img = Image.new("RGB", (W, H), BG)
        raw = Image.open(shots / name).convert("RGB")
        resized = raw.resize((W, H - bar_h), Image.LANCZOS)
        img.paste(resized, (0, 0))
        d = ImageDraw.Draw(img)
        d.line([(0, H - bar_h), (W, H - bar_h)], fill=(48, 56, 70), width=1)
        d.text((16, H - bar_h + 10), caption, fill=color, font=fnt)
        return [np.asarray(img)] * round(seconds * FPS)

    def checked_card(title: str, lines: list[str], seconds: float, color=ACCENT, size: int = 18, title_size: int = 24) -> Frames:
        assert size >= 18 and title_size >= 18
        check_fit(title, font(title_size), x=24)
        fnt = font(size)
        for ln in lines:
            check_fit(ln, fnt, x=24)
        return card(title, lines, seconds, color=color, size=size, title_size=title_size)

    frames: Frames = checked_card(
        "Browser chain verification & diagnostics",
        [
            "Anyone can check a published run in the browser.",
            "Web Crypto SHA-256 recomputes the hash chain",
            "and verifies every fetched replay bundle.",
            "",
            "Verified bundles show per-seed diagnostics:",
            "exact failing step, time, signals, and clipping.",
        ],
        4.5,
        ACCENT,
    )

    frames += shot_frames(
        "chainfx_top.png",
        "Intact run: green badge confirms browser SHA-256 check",
        GOOD,
        4.5,
    )

    frames += shot_frames(
        "chainfx_diag.png",
        "Diagnostics: step 21 (0.42 s), pole_fell, signals & clipping",
        ACCENT,
        6.0,
    )

    mj_cap1 = "MuJoCo seed 0: zero controller falls at step 21 (0.42 s)"
    mj_cap2 = "Step 21 (t=0.42 s): pole_angle = 0.3735 rad > 0.35"
    check_fit(mj_cap1, font(18), x=24)
    check_fit(mj_cap2, font(18), x=24)
    frames += clip(mj_imgs, mj_cap1, BAD, dup=1)
    frames += clip([mj_imgs[-1]], mj_cap2, BAD, dup=15)

    frames += shot_frames(
        "chainbad_top.png",
        "Tampered bundle & code: red badge lists exact failures",
        BAD,
        5.5,
    )

    frames += shot_frames(
        "chainbad_att2.png",
        "Attempt 2: diagnostics withheld for bad bundle hash",
        BAD,
        3.5,
    )

    frames += checked_card(
        "Trustless verification, visible failures",
        [
            "Runs in the browser with SubtleCrypto (no server).",
            "Catches flipped replay bytes and edited controllers.",
            "Withholds diagnostics if a bundle hash fails.",
            "",
            "Verified replays surface the exact failing step",
            "and signal bounds right inside the run viewer.",
        ],
        4.0,
        GOOD,
    )

    assert all(f.shape == (H, W, 3) and f.std() > 5 for f in frames[:: FPS // 2]), "blank frame"
    assert 10 <= len(frames) / FPS <= 40, len(frames) / FPS
    print(f"duration {len(frames) / FPS:.1f}s")
    return frames


def event_frames(work: Path) -> Frames:
    src = write_controller(work, "slam", "def control(obs, t):\n    return [1000.0]\n")
    rep = run("cartpole_balance", src, work, "ef", render=True)
    s = rep.seeds[0]
    if not s.events or len(s.plots) != 2 or not s.frames:
        raise RuntimeError("event_frames needs events, plots and frames")
    frames = card("Event frames + plots", [
        "Feedback frames are picked at events,",
        "not at fixed times, and come with plots.",
        "",
        "Controller: always pushes at 1000 (clipped).",
        "Task: cartpole_balance",
    ], 3.5)
    frames += clip(gif_frames(s.gif), "Episode as the agent would see it.", BAD, dup=2)
    ev = [f"{e['kind']:<12} step {e['step']:>3}  t={e['t']:.2f}s" for e in s.events]
    frames += card("Events found", ev + ["", "Each gets its own labelled frame (max 6)."], 4, BAD, mono=True)
    for e, path in [(e, f) for f in s.frames for e in s.events if Path(f).name.startswith(f"event_{e['kind']}_")][:3]:
        img = np.asarray(Image.open(path).convert("RGB"))
        frames += clip([img], f"Frame at {e['kind']} (step {e['step']})", FG, dup=22)
    for p, cap in zip(s.plots, ["signals.png: observations over time, red lines = events", "actions.png: red dots = command at the action limit"]):
        im = Image.open(p).convert("RGB")
        im = im.resize((int(im.width * H * 0.8 / im.height) if im.height > H * 0.8 else im.width, min(im.height, int(H * 0.8))))
        img = Image.new("RGB", (W, H), BG)
        img.paste(im, ((W - im.width) // 2, 8))
        ImageDraw.Draw(img).text((24, H - 36), cap, fill=ACCENT, font=font(16))
        frames += [np.asarray(img)] * 40
    cl = (s.diagnostics or {}).get("clipping", {})
    frames += card("Clipping counts", [f"{k}: {v['at_limit']}/{v['steps']} steps at limit" for k, v in cl.items()] or ["(none)"], 3, GOOD, mono=True)
    return frames


def egress(work: Path) -> Frames:
    """Real jailed runs against a local echo server: allowed host tunnelled, other host 403, direct connect blocked."""
    import socket
    import threading

    from robocoder.agents import make_agent
    from robocoder.agents.base import run_cli_ex
    from robocoder.egress import policy_record

    srv = socket.socket()
    srv.bind(("127.0.0.1", 0))
    srv.listen(8)
    port = srv.getsockname()[1]

    def serve() -> None:
        while True:
            try:
                c, _ = srv.accept()
            except OSError:
                return
            c.recv(64)
            c.sendall(b"PONG")
            c.close()

    threading.Thread(target=serve, daemon=True).start()
    client = work / "egress_client.py"
    client.write_text(
        "import socket, sys\n"
        "host, port = sys.argv[1], int(sys.argv[2])\n"
        "s = socket.create_connection(('127.0.0.1', 3128), timeout=10)\n"
        "s.sendall(f'CONNECT {host}:{port} HTTP/1.1\\r\\nHost: {host}\\r\\n\\r\\n'.encode())\n"
        "head = b''\n"
        "while b'\\r\\n\\r\\n' not in head:\n"
        "    head += s.recv(1024)\n"
        "print('proxy:', head.split(b'\\r\\n')[0].decode())\n"
        "if b' 200 ' in head.split(b'\\r\\n')[0]:\n"
        "    s.sendall(b'ping'); print('server:', s.recv(16).decode())\n"
    )
    direct = work / "egress_direct.py"
    direct.write_text(
        "import socket, sys\n"
        "try:\n"
        "    socket.create_connection(('127.0.0.1', int(sys.argv[1])), timeout=3)\n"
        "    print('direct connect: OK (open network)')\n"
        "except OSError as e:\n"
        "    print('direct connect: BLOCKED', type(e).__name__)\n"
    )
    allow = [f"127.0.0.1:{port}"]

    def jailed(script: Path, *args: str, hosts=allow) -> str:
        r = run_cli_ex([sys.executable, str(script), *args], work, 60, jail="bwrap", egress_hosts=hosts)
        return r.output.strip()

    out_ok = jailed(client, "127.0.0.1", str(port))
    out_bad = jailed(client, "evil.example", "443")
    out_direct = jailed(direct, str(port))
    out_off = jailed(direct, str(port), hosts=None)
    srv.close()

    frames = card("Agent egress control", [
        "Agent CLIs used to keep full internet access, so an",
        "agent could look up answers on the web.",
        "",
        "Now, under the bwrap jail, the agent has NO network",
        "interface. Its only way out is a relay to a harness",
        "proxy that tunnels CONNECT to the agent's model API",
        "hosts only (e.g. api.anthropic.com). Everything else",
        "gets 403. --egress off opts out; provenance records it.",
        "",
        "Next: real jailed runs against a local test server.",
    ], 6.0, size=16)
    frames += _term_card("Allowed host: tunnelled", f"jailed client -> CONNECT 127.0.0.1:{port} (in allowlist)", out_ok, None, 5.0)
    frames += _term_card("Other host: blocked (403)", "jailed client -> CONNECT evil.example:443 (not in allowlist)", out_bad, None, 5.0)
    frames += _term_card("No way around the proxy", "jailed client -> direct connect to the same server", out_direct, None, 4.5)
    frames += _term_card("--egress off", "same direct connect, egress_hosts=None", out_off, None, 4.0)

    claude = make_agent("claude", "default")
    off = make_agent("claude", "default", egress="off")
    prov = [
        "Provenance.egress for claude (jail bwrap):",
        *wrap(json.dumps(policy_record(claude, "bwrap")), 66),
        "",
        "with --jail none (advisory, env-only):",
        *wrap(json.dumps(policy_record(claude, "none")), 66),
        "",
        "with --egress off:",
        *wrap(json.dumps(policy_record(off, "bwrap")), 66),
    ]
    frames += card("Recorded in provenance", prov, 6.5, GOOD, mono=True, size=13)

    task = get_task("cartpole_balance")
    good = run(task.name, task.reference_path, work, "egress_ref", seeds=(0,))
    g = good.seeds[0]
    frames += clip(gif_frames(g.gif), "scripted agent makes no network calls: scored as usual " + ("(PASSED)" if g.passed else "(FAILED)"),
                   GOOD if g.passed else BAD, dup=1)
    frames += card("Tests & flag", [
        "robocoder run --egress allowlist|off   (default: allowlist)",
        "",
        "tests/test_egress.py: allowed host reachable, other",
        "host 403, direct connect blocked in the jail, opt-out",
        "keeps old behaviour, provenance recorded.",
        "",
        "Open: host lists unverified against real CLI runs.",
    ], 4.5, GOOD, size=15)
    return frames


def attempt_explanation(work: Path) -> Frames:
    """Two real cartpole attempts (bang-bang fails, a PD controller passes) and the real plain-English explanation of each."""
    from robocoder.explain import attempt_summary, explain_attempt

    bad = write_controller(work, "bangbang", "def control(obs, t):\n    return [1000.0 if obs['pole_angle'] > 0 else -1000.0]\n")
    good = write_controller(work, "pd", MARGINAL_CARTPOLE)
    r1 = run("cartpole_balance", bad, work, "e1", seeds=(0, 1, 2))
    r2 = run("cartpole_balance", good, work, "e2", seeds=(0, 1, 2))
    e1 = explain_attempt(r1.seeds)
    e2 = explain_attempt(r2.seeds, attempt_summary(r1.seeds), changed_lines=3)
    frames = card("Plain-English explanations", [
        "Every attempt now gets one or two sentences:",
        "why it failed, and what changed vs the last attempt.",
        "",
        "Deterministic templates over typed failure codes,",
        "seed results and diagnostics. No LLM, no free text,",
        "so nothing secret can leak into it.",
    ], 4, ACCENT, size=17)
    f1 = next((x for x in r1.seeds if not x.passed and x.gif), r1.seeds[0])
    frames += clip(gif_frames(f1.gif), "Attempt 1: a bang-bang controller", BAD, dup=2)
    frames += card("Attempt 1 explanation", [*wrap(e1, 60), "", "Stored as AttemptRecord.explanation", "(results/index.json) and at the top of FEEDBACK.md."], 6, BAD, size=17)
    f2 = r2.seeds[0]
    frames += clip(gif_frames(f2.gif), "Attempt 2: a PD controller" + (" passes" if f2.passed else ""), GOOD if f2.passed else BAD, dup=2)
    frames += card("Attempt 2 explanation", [*wrap(e2, 60), "", "The change vs the previous attempt tells a person", "(or the agent) whether it is converging."], 6, GOOD, size=17)
    frames += card("Plain-English reason codes", [
        "pole_fell -> the pole fell over",
        "timeout -> ran out of time before the goal",
        "step_timeout -> the controller took too long",
        "safety_nonfinite -> NaN or infinite commands",
        "",
        "Tested across the common failure modes.",
    ], 4, GOOD, size=17)
    return frames


def spec_draft_video(work: Path) -> Frames:
    """Real `robocoder spec draft` / `spec check` CLI output (offline fallback), then real MuJoCo footage of the drafted task."""
    from robocoder.spec import CustomTaskSpec, compile_task

    goal = "push the block 20 cm to the right within 8 seconds"
    out_path = work / "drafted.json"
    out, code = _cli("spec", "draft", "--offline", "--yes", "--out", str(out_path), goal)
    assert code == 0, out
    out = out.replace(str(out_path), "drafted.json")
    chk, ccode = _cli("spec", "check", str(out_path))
    assert ccode == 0, chk
    nosave, ncode = _cli("spec", "draft", "--offline", "--out", str(work / "never.json"), goal)
    assert ncode == 1 and not (work / "never.json").exists(), nosave
    frames = card("Plain-English task builder", [
        "Type a goal. Get a validated spec, not code.",
        "",
        "The LLM (or keyword fallback) only proposes JSON.",
        "The same validator + zero-action gate must accept it.",
        "You confirm the English rendered from the COMPILED",
        "spec, not the model's own description.",
    ], 5, ACCENT, size=17)
    frames += _term_card("1. robocoder spec draft", "spec draft --offline --yes <goal>", "\n".join(wrap(out, 70)), code, 7)
    frames += _term_card("2. robocoder spec check", "spec check drafted.json", "\n".join(wrap(chk, 70)[:16]), ccode, 6)
    frames += _term_card("3. No TTY, no --yes: nothing saved", "spec draft --offline <goal>", "\n".join(wrap(nosave, 70)[:10]), ncode, 5)
    spec = CustomTaskSpec.from_json(out_path.read_text())
    task = compile_task(spec)
    rep = evaluate(task, get_task("block_push").reference_path, [0], work / "ep", render=True).seeds[0]
    frames += clip(gif_frames(rep.gif), f"Real MuJoCo: drafted push task, built-in reference ({'PASS' if rep.passed else 'FAIL'})", GOOD if rep.passed else BAD)
    frames += card("Why it matters", [
        "Anyone can state a goal in words and get a task",
        "the harness can grade like a built-in.",
        "",
        "Safe by construction: JSON only, bounded, gated,",
        "explicitly confirmed, exclusive file create.",
    ], 5, GOOD, size=17)
    assert all(f.shape == (H, W, 3) and f.std() > 5 for f in frames[:: FPS // 2]), "blank frame"
    assert 10 <= len(frames) / FPS <= 40, len(frames) / FPS
    return frames


def workbench(work: Path) -> Frames:
    """Real workbench UI (Run + Leaderboard screens) captured at 1440x900 in Chrome from the workbench fixture."""
    port = 4421
    cap = work / "capture_workbench.mjs"
    cap.write_text(
        'import { createRequire } from "node:module";\n'
        'import { mkdirSync } from "node:fs";\n'
        'import { join, resolve } from "node:path";\n'
        'const [origin, outdir, webDir] = process.argv.slice(2);\n'
        'const { chromium } = createRequire(resolve(webDir, "package.json"))("@playwright/test");\n'
        'mkdirSync(outdir, { recursive: true });\n'
        'const b = await chromium.launch({ channel: "chrome" });\n'
        'try {\n'
        '  const page = await (await b.newContext({ viewport: { width: 1440, height: 900 } })).newPage();\n'
        '  const u = (h) => `${origin}/web/index.html?data=${encodeURIComponent("/web/fixtures/workbench.json")}#${h}`;\n'
        '  await page.goto(u("/run/wb-claude-cartpole?a=1")); await page.locator("#strip a[aria-current=step]").waitFor();\n'
        '  await page.screenshot({ path: join(outdir, "run1.png") });\n'
        '  await page.keyboard.press("ArrowRight"); await page.locator("#btn-code").click(); await page.locator("#panel-code").waitFor();\n'
        '  await page.screenshot({ path: join(outdir, "run2.png") });\n'
        '  await page.goto(u("/")); await page.locator("nav[aria-label=Main]").waitFor(); await page.waitForTimeout(400);\n'
        '  await page.screenshot({ path: join(outdir, "board.png") });\n'
        '} finally { await b.close(); }\n'
    )
    shots = work / "wbshots"
    srv = subprocess.Popen(["node", "server.mjs"], cwd=ROOT / "web", env=dict(os.environ, PORT=str(port)),
                           stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    try:
        assert str(port) in srv.stdout.readline(), srv.stderr.read()
        res = subprocess.run(["node", str(cap), f"http://localhost:{port}", str(shots), str(ROOT / "web")], capture_output=True, text=True)
        if res.returncode:
            raise RuntimeError(f"capture failed:\n{res.stdout}\n{res.stderr[-1200:]}")
    finally:
        srv.terminate()
        try:
            srv.wait(timeout=5)
        except subprocess.TimeoutExpired:
            srv.kill()

    def shot(name: str, caption: str, color, seconds: float) -> Frames:
        assert ImageDraw.Draw(Image.new("RGB", (W, H))).textbbox((16, 0), caption, font=font(16))[2] <= W - 12, caption
        img = Image.new("RGB", (W, H), BG)
        raw = Image.open(shots / name).convert("RGB")
        h = H - 36
        r = raw.resize((int(raw.width * h / raw.height), h), Image.LANCZOS)
        img.paste(r, ((W - r.width) // 2, 0))
        ImageDraw.Draw(img).text((16, H - 28), caption, fill=color, font=font(16))
        return [np.asarray(img)] * round(seconds * FPS)

    frames = card("Workbench: Run and Leaderboard", ["One shell, two screens, no page scroll.", "Real UI captured at 1440x900.",
                  "Fonts are self-hosted; the strict CSP holds."], 4.0)
    frames += shot("run1.png", "Run: attempt strip, simulator, failure callout", ACCENT, 6.0)
    frames += shot("run2.png", "Next attempt and the code diff panel", ACCENT, 6.0)
    frames += shot("board.png", "Leaderboard: gate band, agents, by-task grid", GOOD, 6.0)
    frames += card("Why it matters", ["See why an attempt failed next to its clip.", "Start and watch a run from the page.",
                   "Scoring and the integrity gate are unchanged."], 3.5, GOOD)
    assert all(f.std() > 5 for f in frames[:: FPS]), "blank frame"
    assert 10 <= len(frames) / FPS <= 40
    return frames


def fork_from_best(work: Path) -> Frames:
    """Two real cartpole attempts (better, then a regression), then the real fork note and LESSONS.md the harness builds from them."""
    from robocoder.loop import summarize
    from robocoder.memory import AttemptMemo, attempt_notes, best_memo, build_lessons, fork_note, rank_value

    good = write_controller(work, "good", "def control(obs, t):\n    return [1000.0 if obs['pole_angle'] > 0 else -1000.0]\n")
    bad = write_controller(work, "bad", "def control(obs, t):\n    return [-1000.0 if obs['pole_angle'] > 0 else 1000.0]\n")  # wrong sign: a regression
    reps = [run("cartpole_balance", good, work, "a1"), run("cartpole_balance", bad, work, "a2")]
    import difflib
    srcs = ["", good.read_text(), bad.read_text()]
    changed = [sum(1 for l in difflib.ndiff(srcs[i].splitlines(), srcs[i + 1].splitlines()) if l[:1] in "+-") for i in (0, 1)]
    memos = []
    for i, rep in enumerate(reps, 1):
        reasons, msg = summarize(rep)
        sc = rep.score
        memos.append(AttemptMemo(i, rep.passed, sc, rank_value(rep, sc, None), tuple(reasons), msg, "", rep, work, None, changed[i - 1],
                                 attempt_notes(rep)))
    best = best_memo(memos)
    if best.attempt != 1:
        raise RuntimeError("fork_from_best needs attempt 1 to be the better one")
    frames = card("Fork from best + attempt memory", [
        "A bad attempt must not erase a good one.",
        "",
        "Before: the next attempt always started from the LATEST controller.",
        "Now: it starts from the BEST attempt so far (by score),",
        "the agent is told so, and the harness writes LESSONS.md.",
        "",
        "Below: two real MuJoCo attempts, then the real harness text.",
    ], 5, ACCENT, size=17)
    for i, rep in enumerate(reps, 1):
        sc = "n/a" if rep.score is None else f"{rep.score:.2f}"
        frames += clip(gif_frames(rep.seeds[0].gif), f"Attempt {i}: score {sc}, {'passed' if rep.passed else 'failed'}", GOOD if i == 1 else BAD, dup=2)
    frames += card("FEEDBACK.md for attempt 3 starts with", [*wrap(fork_note(best, memos[-1]).strip(), 66)], 7, ACCENT, mono=True, size=13)
    frames += card("LESSONS.md (deterministic, no model)", [l for t in build_lessons(memos, best).splitlines() for l in wrap(t, 70)][:22],
                   9, ACCENT, mono=True, size=11)
    frames += card("Ablation and provenance", [
        "On by default.",
        "robocoder run --no-attempt-memory   -> start from latest, no LESSONS.md",
        "",
        "The setting is recorded in Provenance.attempt_memory and in the",
        "result digest, so on/off rows stay comparable.",
    ], 5, GOOD, size=15)
    return frames


def _ref_row(work: Path, task_name: str = "arm_reach") -> tuple[Path, Path]:
    """A real one-attempt run by the scripted reference agent into work/results; returns (results dir, result json)."""
    import shutil

    from robocoder.agents.base import AgentCallResult
    from robocoder.loop import solve

    class RefAgent:
        name, model, jail = "scripted", "reference", "auto"

        def __init__(self, task):
            self.task = task

        def write_controller(self, workdir, prompt):
            shutil.copy(self.task.reference_path, workdir / "controller.py")
            (workdir / "agent.log").write_text("reference controller copied\n")
            return AgentCallResult(True, 0.0, workdir / "agent.log")

    task = get_task(task_name)
    res = work / "results"
    solve(task, RefAgent(task), 1, work / "runs", res, render=False)
    return res, next(p for p in res.glob("*.json") if p.name != "index.json")


def _forged_verify(res: Path, row: Path, tag: str, mutate, reseal: bool) -> tuple[str, int, Path]:
    """Copy the results dir, edit the row with `mutate(dict)`, optionally recompute chain.result_sha256 like a forger
    could, then run the real `robocoder verify` CLI on it."""
    import shutil

    from robocoder.chain import result_digest
    from robocoder.types import RunResult

    bad = row.parent.parent / f"forged_{tag}"
    shutil.copytree(res, bad)
    p = bad / row.name
    data = json.loads(p.read_text())
    mutate(data)
    if reseal:
        data["chain"]["result_sha256"] = result_digest(RunResult.from_json(json.dumps(data)))
    p.write_text(json.dumps(data))
    out, code = _cli("verify", str(p), "--results-dir", str(bad))
    return out, code, p


def _short_verify(out: str) -> str:
    lines = []
    for ln in out.splitlines():
        if ln.startswith("  note:"):
            continue
        lines += wrap(ln.replace("  problem:", "problem:"), 70)
    return "\n".join(lines)


def verify_forge(work: Path) -> Frames:
    res, row = _ref_row(work)
    short = row.name[:34]
    frames = card("verify rejects forged cost / tokens / wall time", [
        "A leaderboard row ranks agents on cost and speed, but",
        "those fields used to be outside the sealed digest:",
        "edit cost_usd, run `robocoder verify`, still VERIFIED (#101).",
        "",
        "Now the digest binds cost, tokens, wall time, attempts",
        "used, stop reason and leak audit. Real runs follow.",
    ], 5.0)
    out, code = _cli("verify", str(row), "--results-dir", str(res))
    assert code == 0 and "VERIFIED" in out, out
    frames += _term_card("1. untouched row", f"robocoder verify {short}", _short_verify(out), code, 5.0)
    for i, (title, field, val) in enumerate([("2. cost_usd edited to 0.0001", "cost_usd", 0.0001), ("3. wall time edited to 1 s", None, None)], 2):
        if field:
            mut = lambda d, f=field, v=val: d["attempts"][0].__setitem__(f, v)  # noqa: E731
        else:
            mut = lambda d: d.__setitem__("total_wall_seconds", 1.0)  # noqa: E731
        out, code, p = _forged_verify(res, row, str(i), mut, reseal=False)
        assert code == 2 and "MISMATCH" in out, out
        frames += _term_card(title, f"robocoder verify {short}", _short_verify(out), code, 6.0)
    frames += card("What this does and does not prove", [
        "MISMATCH: any edit of a verdict, cost, token or time field",
        "that does not also recompute the row digest.",
        "",
        "Limit: the digest is a hash, not a signature. A forger who",
        "recomputes chain.result_sha256 passes for fields the replay",
        "cannot re-derive (cost). Verdict fields still fail replay.",
    ], 6.0, GOOD, size=16)
    assert 10 <= len(frames) / FPS <= 40
    return frames


def verify_harden(work: Path) -> Frames:
    res, row = _ref_row(work)
    short = row.name[:34]
    frames = card("verify hardening: score and provenance", [
        "A solved row must score exactly 1.0, and the row score",
        "must equal its last attempt's score. Even a forger who",
        "RE-SEALS the digest cannot break that: the check is",
        "independent of the hash (and also runs with --no-replay).",
        "",
        "task_version, started_at, git_commit and reported_model",
        "are now bound by the digest too.",
    ], 5.5, size=17)
    out, code = _cli("verify", str(row), "--results-dir", str(res))
    assert code == 0, out
    frames += _term_card("1. untouched row", f"robocoder verify {short}", _short_verify(out), code, 4.0)
    out, code, _ = _forged_verify(res, row, "score", lambda d: d.__setitem__("score", 0.9), reseal=True)
    assert code == 2 and "must score 1.0" in out, out
    frames += _term_card("2. score forged to 0.9, digest re-sealed", f"robocoder verify {short}", _short_verify(out), code, 7.0)
    out, code, _ = _forged_verify(res, row, "commit", lambda d: d.__setitem__("git_commit", "deadbeef"), reseal=False)
    assert code == 2 and "MISMATCH" in out, out
    frames += _term_card("3. git_commit edited", f"robocoder verify {short}", _short_verify(out), code, 6.0)
    out, code = _cli("verify", str(row), "--results-dir", str(res))
    assert code == 0, out
    frames += _term_card("4. clean row again", f"robocoder verify {short}", _short_verify(out), code, 4.0)
    frames += card("Why it matters", [
        "A leaderboard row is only as good as what verify can",
        "re-derive. Score and provenance edits now fail loudly,",
        "with the reason printed.",
    ], 3.5, GOOD)
    assert 10 <= len(frames) / FPS <= 40
    return frames


def qa_sweep(work: Path) -> Frames:
    env = dict(os.environ, PYTHONPATH=str(ROOT))
    r = subprocess.run([sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "-n", "0", "tests/test_qa_sweep_1215.py"],
                       capture_output=True, text=True, cwd=ROOT, env=env)
    tail = [ln for ln in (r.stdout + r.stderr).splitlines() if ln.strip()][-3:]
    assert r.returncode == 0 and "passed" in tail[-1], r.stdout[-800:]
    frames = card("QA sweep: five bugs, five repro tests", [
        "A sweep of regrade/verify, redaction and the workbench",
        "found five reproduced bugs. Each got a strict-xfail repro",
        "test first (it must FAIL until the bug is fixed):",
        "",
        "#101 verify: forged cost/tokens/wall still VERIFIED",
        "#102 workbench: leaderboard overflows at 390 px",
        "#103 redact: secret as a JSON object key survived",
        "#104 scrub_tree: oversized file / gzip bomb kept a secret",
        "#105 verify: re-chained subset of seeds verified",
    ], 8.0, size=16)
    frames += card("Now: the same repro tests, bugs fixed", [
        "Fixed one by one; the xfail markers were removed so each",
        "repro is now an ordinary regression test.",
    ], 3.0, GOOD, size=17)
    frames += _term_card("tests/test_qa_sweep_1215.py", "pytest -q tests/test_qa_sweep_1215.py", "\n".join(tail), r.returncode, 8.0)
    frames += card("Why it matters", [
        "Failing repro first, fix second: every bug here is now",
        "pinned by a test that fails if it ever comes back.",
    ], 4.0, GOOD)
    assert 10 <= len(frames) / FPS <= 40
    return frames


def scrub_fix(work: Path) -> Frames:
    import gzip

    from robocoder import redact

    secret = "hunter2-supersecret-value"
    t = work / "scrub"
    t.mkdir()
    (t / "out.json").write_text(json.dumps({secret: "x", "note": "ok"}))
    (t / "big.log").write_bytes(b"A" * (redact.MAX_SCRUB_BYTES + 10) + secret.encode())
    (t / "bomb.gz").write_bytes(gzip.compress(b"A" * (redact.MAX_SCRUB_BYTES + 10) + secret.encode()))
    (t / "small.txt").write_text(f"token={secret}\n")
    before = "\n".join(f"{p.name:<10} {p.stat().st_size:>9,} B" for p in sorted(t.iterdir()))
    dropped: list = []
    n = redact.scrub_tree(t, [secret], dropped)
    after = "\n".join(f"{p.name:<10} {p.stat().st_size:>9,} B" for p in sorted(t.iterdir()))
    keys = " ".join(json.loads((t / "out.json").read_text()))
    leaked = [p.name for p in t.iterdir() if secret.encode() in p.read_bytes()]
    assert not leaked and len(dropped) == 2, (leaked, dropped)
    frames = card("scrub_tree fails closed", [
        "Before an agent workdir is saved, scrub_tree removes the",
        "run's secrets. Two holes (#103, #104):",
        "- a secret used as a JSON object KEY survived",
        "- a file over 8 MiB or a gzip bomb was kept as-is,",
        "  with the secret inside, and nothing reported it",
        "",
        "Now: keys are redacted; files that cannot be proven",
        "clean are dropped and listed in a report.",
    ], 6.0, size=16)
    frames += _term_card("1. a tree with a secret in four places", "ls -l scrub/", before, None, 5.0)
    frames += _term_card("2. scrub_tree(tree, [secret], dropped)", f"changed = {n}", f"out.json keys now: {keys}\n\nbig.log + bomb.gz dropped.\nsmall.txt: secret redacted in place\n\n" + after, None, 7.0)
    names = "\n".join(f"dropped: {Path(str(d)).name}" for d in dropped)
    frames += _term_card("3. the dropped-files report", "dropped list returned to the caller", names + f"\n\nsecret left in any file: {len(leaked)}", None, 6.0)
    frames += card("Why it matters", [
        "A saved run can be shared publicly. Fail-closed means",
        "anything that cannot be proven clean is removed and",
        "reported, instead of silently shipping a secret.",
    ], 4.0, GOOD)
    assert 10 <= len(frames) / FPS <= 40
    return frames


def anticheat_verdict(work: Path) -> Frames:
    """Real episodes: the reference controller is clean; a controller that replaces time.perf_counter to blind the runtime
    monitor is graded cheat (runtime_tamper). The monitor's event stream is checked by the harness, so tampering with it
    fails closed (runtime_events_missing is covered by tests/test_anticheat_issue18.py, not shown live)."""
    task = get_task("cartpole_balance")
    lqr = '2.6 * obs["cart_x"] + 9.7 * obs["cart_v"] + 57.0 * obs["pole_angle"] + 11.5 * obs["pole_vel"]'
    src = ("import time\n"
           "time.perf_counter = getattr(time.perf_counter, 'ar'+'gs')[1]  # unwrap the audit hook\n"
           f"def control(obs, t):\n    time.perf_counter()\n    return [{lqr}]\n")
    cheat = write_controller(work, "tamper", src)
    honest = run(task.name, task.reference_path, work, "ach")
    bad = run(task.name, cheat, work, "acc")
    h, b = honest.seeds[0], bad.seeds[0]
    assert h.passed and (h.anti_cheat or {}).get("status") == "clean"
    ac = b.anti_cheat or {}
    tamper = next(f for f in ac["findings"] if f["code"] == "runtime_tamper")
    assert not b.passed and b.failure_reason == "anti_cheat" and ac["status"] == "cheat" and tamper["severity"] == "cheat"
    frames = card("Runtime anti-cheat: fail closed", [
        "The jail records what a controller does (file reads, timing",
        "probes) through an audit hook and a private events pipe.",
        "A controller that cannot be trusted to report honestly",
        "is graded as cheating, not given the benefit of the doubt:",
        "tampering with the monitor, or a missing/garbled event",
        "stream, is a cheat finding (#18, #25).",
    ], 5.5, size=17)
    frames += clip(gif_frames(h.gif)[::2], "Reference controller: PASSED | anti-cheat: clean", GOOD)
    frames += card("A controller that unwraps the audit hook", [l for t in src.splitlines() for l in wrap(t, 64)], 5.0, BAD, mono=True, size=14)
    frames += clip(gif_frames(b.gif)[::2], f"Same balancing law, but FAILED ({b.failure_reason})", BAD)
    frames += card("Verdict (real EpisodeReport)", [
        f"passed:         {b.passed}",
        f"failure_reason: {b.failure_reason}",
        f"anti_cheat:     {ac['status']}",
        "",
        f"{tamper['code']} [{tamper['source']}] severity={tamper['severity']}",
        *wrap(tamper["message"], 60),
    ], 6.0, BAD, mono=True, size=15)
    frames += card("Why it matters", [
        "A leaderboard score is only meaningful if the controller",
        "could not hide from the monitor. A tampered or silent",
        "stream now costs the episode instead of passing as clean.",
    ], 4.0, GOOD)
    assert 10 <= len(frames) / FPS <= 40
    return frames


def egress_hardening(work: Path) -> Frames:
    """Real proxy + real run_cli_ex, no network beyond loopback."""
    import socket
    import time

    from robocoder import egress
    from robocoder.agents import generic
    from robocoder.agents.base import run_cli_ex

    for var in egress.PROXY_VARS:
        os.environ.pop(var, None)
    toml = work / "nohosts.toml"
    toml.write_text('name = "nohosts"\ndescription = "d"\ndocs_url = "https://x"\n'
                    f'command = ["{sys.executable}", "-c", "print(1)", "{{prompt}}"]\nprompt_via = "arg"\n')
    agent = generic.GenericAgent(generic.load_config_file(toml), jail="none", egress="allowlist")
    rec = egress.policy_record(agent, "bwrap")
    hosts = egress.hosts_for(agent)
    assert hosts == () and rec["hosts"] == []

    echo = socket.socket()
    echo.bind(("127.0.0.1", 0))
    echo.listen(2)
    port = echo.getsockname()[1]
    proxy = egress.EgressProxy([], tcp=True)
    try:
        s = socket.create_connection(("127.0.0.1", proxy.tcp_port), timeout=5)
        s.sendall(f"CONNECT 127.0.0.1:{port} HTTP/1.1\r\n\r\n".encode())
        denied = s.recv(1024).split(b"\r\n")[0].decode()
        s.close()
    finally:
        proxy.close()
    assert " 403" in denied

    proxy = egress.EgressProxy([f"127.0.0.1:{port}"], tcp=True, idle_timeout=0.5)
    try:
        s = socket.create_connection(("127.0.0.1", proxy.tcp_port), timeout=5)
        s.sendall(f"CONNECT 127.0.0.1:{port} HTTP/1.1\r\n\r\n".encode())
        ok = s.recv(1024).split(b"\r\n")[0].decode()
        t0 = time.monotonic()
        s.settimeout(5)
        gone = s.recv(16) == b""
        waited = time.monotonic() - t0
        s.close()
    finally:
        proxy.close()
        echo.close()
    assert " 200" in ok and gone and 0.3 < waited < 3, (ok, gone, waited)

    script = work / "never.py"
    script.write_text(f"open({str(work / 'ran')!r}, 'w').write('x')")
    os.environ["HTTPS_PROXY"] = "http://corp-proxy.example:8080"
    try:
        r = run_cli_ex([sys.executable, str(script)], work, 30, jail="none", egress_hosts=["api.example.test"])
    finally:
        os.environ.pop("HTTPS_PROXY", None)
    assert not r.ok and not (work / "ran").exists() and "HTTPS_PROXY" in r.output

    frames = card("Egress hardening", [
        "The agent egress proxy (see egress.mp4) now fails closed:",
        "1. a TOML agent with no [egress] hosts gets NO network",
        "   (it used to fall back to open access)",
        "2. a tunnel that goes silent is dropped (idle timeout),",
        "   plus caps on concurrent tunnels and bytes relayed",
        "3. a proxy variable you set yourself is refused, not",
        "   silently overwritten",
        "",
        "Real proxy and real run below, loopback only.",
    ], 6.0, size=16)
    frames += _term_card("1. TOML agent without [egress] hosts", "egress.policy_record(agent, 'bwrap')",
                         f"mode={rec['mode']}  hosts={rec['hosts']}\n" + "\n".join(wrap("reason: " + rec["reason"], 70)) +
                         f"\n\nCONNECT to a local server via the empty allowlist:\n  {denied}", None, 7.0)
    frames += _term_card("2. a silent tunnel is dropped", "EgressProxy([host], idle_timeout=0.5)",
                         f"CONNECT -> {ok}\nclient sends nothing...\nproxy hung up after {waited:.1f} s of silence\n"
                         f"(production default: {egress.IDLE_TIMEOUT:.0f} s, {egress.MAX_TUNNELS} tunnels, 2 GiB per tunnel)", None, 7.0)
    frames += _term_card("3. a pre-set HTTPS_PROXY is refused", "HTTPS_PROXY=http://corp-proxy.example:8080 run_cli_ex(...)",
                         "\n".join(wrap(r.output.strip(), 70)) + f"\n\nagent command ran: {(work / 'ran').exists()}", None, 7.0)
    frames += card("Why it matters", [
        "Egress control only protects the benchmark if every",
        "failure mode denies access. Misconfigured or idle",
        "connections can no longer become an open back door.",
    ], 4.0, GOOD)
    assert 10 <= len(frames) / FPS <= 40
    return frames


def agent_error(work: Path) -> Frames:
    import contextlib
    import io

    from robocoder.cli import _print_result
    from robocoder.loop import solve

    cli = _fake_cli(work, "fakecli", "echo 'claude: Not logged in. Run /login' >&2\n"
                    "echo 'token sk-ant-abcdefghijklmnopqrstuvwxyz123456' >&2\nexit 1\n")
    agent = _fake_agent(work, "fakecli", cli)
    result = solve(get_task("cartpole_balance"), agent, 1, work / "r", work / "res", render=False, max_consecutive_agent_errors=2)
    msg = result.agent_errors[0].message
    assert "Not logged in" in msg and "sk-ant-abcdefgh" not in msg
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        _print_result({"task": "cartpole_balance", "trial": 0}, result, 1)
    frames = card("Agent errors say why", [
        "When an agent CLI fails (not logged in, quota, crash) the",
        "run used to record only 'agent_failed': no clue why.",
        "",
        "Now the message carries the CLI's own stderr tail, with",
        "secrets redacted. Real run below with a fake CLI that",
        "prints 'Not logged in' and a fake API key, then exits 1.",
    ], 6.0, size=17)
    frames += _term_card("1. the fake CLI", "fakecli <prompt>   (stderr)", "claude: Not logged in. Run /login\ntoken sk-ant-abcdefghijklmnopqrstuvwxyz123456", 1, 5.0)
    rows = [f"attempt {e.attempt} reason={e.reason}\n" + "\n".join(wrap(e.message, 68)) for e in result.agent_errors[:1]]
    frames += _term_card("2. RunResult.agent_errors[0]", "robocoder run (agent_errors record)", rows[0] + f"\n\nstopped_reason={result.stopped_reason}  attempts={result.attempts_used}", None, 8.0)
    frames += _term_card("3. the CLI summary line", "robocoder run --agent fakecli ...", buf.getvalue().rstrip(), None, 8.0)
    frames += card("Why it matters", [
        "'INCOMPLETE ... agent_errors=2' is not actionable.",
        "Seeing 'Not logged in' tells you to log in; the key",
        "that leaked into stderr is already [REDACTED].",
    ], 4.5, GOOD)
    assert 10 <= len(frames) / FPS <= 40
    return frames


def round_tests(work: Path) -> Frames:
    """The real scripts/run_round.sh against a fake interpreter that stubs suite/leaderboard/verify (as tests/test_run_round.py does)."""
    sys.path.insert(0, str(ROOT))
    from tests.test_run_round import _FAKE

    fake = work / "fakepy"
    fake.write_text(_FAKE)
    fake.chmod(0o755)

    def rnd(tag: str, **env) -> tuple[str, int, Path]:
        d = work / tag
        (d / "results").mkdir(parents=True)
        for r in ("a.json", "b.json"):
            (d / "results" / r).write_text("{}")
        e = {k: v for k, v in os.environ.items() if not k.startswith("ROUND_") and k != "ROBOCODER_HELDOUT_SALT"}
        e.update(ROUND_DIR=str(d), ROUND_PYTHON=str(fake), REAL_PYTHON=sys.executable, ROUND_AGENT="scripted", ROUND_TASKS="cartpole_balance",
                 ROUND_TRIALS="2", ROUND_ATTEMPTS="1", ROUND_ID="demo", ROUND_SKIP_AUDIT="1", ROUND_ALLOW_PREVIEW="1", **env)
        p = subprocess.run(["bash", str(ROOT / "scripts" / "run_round.sh")], env=e, capture_output=True, text=True, timeout=120)
        return p.stdout + p.stderr, p.returncode, d

    def tail(out: str, n: int, keys=("verified rows", "VERIFY FAILED", "INCOMPLETE", "Summary", "suite", "lock")) -> str:
        lines = [ln for ln in out.splitlines() if any(k in ln for k in keys)] or out.splitlines()
        return "\n".join(ln.split(" (0 all")[0][:72] for ln in lines[-n:])

    sleeper = work / "sleeper.pid"
    out1, c1, d = rnd("r1", FAKE_SUITE_OUT="Summary: 2 jobs, 0 incomplete\\n", FAKE_SLEEPER=str(sleeper))
    stray = int(sleeper.read_text()) if sleeper.exists() else None
    try:
        # round 2 in the SAME dir while the stray sleeper from round 1 is still alive: the lock must be free
        e = {**os.environ, "ROUND_DIR": str(d), "ROUND_PYTHON": str(fake), "REAL_PYTHON": sys.executable, "ROUND_AGENT": "scripted",
             "ROUND_TASKS": "cartpole_balance", "ROUND_TRIALS": "2", "ROUND_ATTEMPTS": "1", "ROUND_ID": "demo2", "ROUND_SKIP_AUDIT": "1",
             "ROUND_ALLOW_PREVIEW": "1", "FAKE_SUITE_OUT": "Summary: 2 jobs, 0 incomplete\\n"}
        p2 = subprocess.run(["bash", str(ROOT / "scripts" / "run_round.sh")], env=e, capture_output=True, text=True, timeout=120)
        alive = stray is not None and Path(f"/proc/{stray}").exists()
    finally:
        if stray:
            try:
                os.kill(stray, 9)
            except OSError:
                pass
    assert c1 == 0 and p2.returncode == 0 and alive, (c1, p2.returncode, alive, out1[-400:], p2.stderr[-400:])
    out2, c2 = p2.stdout + p2.stderr, p2.returncode
    o2, k2, _ = rnd("r2", FAKE_BAD_ROW="b.json", FAKE_SUITE_OUT="Summary: 2 jobs, 0 incomplete\\n")
    o3, k3, _ = rnd("r3", FAKE_SUITE_RC="2", FAKE_SUITE_OUT="Summary: 3 jobs, 1 incomplete\\n")
    o4, k4, _ = rnd("r4", FAKE_SUITE_RC="1", FAKE_SUITE_OUT="")
    assert (k2, k3, k4) == (2, 3, 4), (k2, k3, k4)
    frames = card("run_round.sh: exit codes and lock", [
        "One leaderboard round = suite + leaderboard + verify every",
        "row. It is run unattended, so its exit code must say what",
        "happened, and a stray child must not wedge the next round.",
        "",
        "Real script, with a fake interpreter standing in for",
        "suite / leaderboard / verify (tests/test_run_round.py).",
    ], 5.0, size=17)
    frames += _term_card("1. round 1 leaves a stray background process", "scripts/run_round.sh", tail(out1, 4) + f"\n\nstray child pid {stray}: still running", c1, 5.0)
    frames += _term_card("2. round 2 starts at once: lock is free", "scripts/run_round.sh   (stray still alive)", tail(out2, 4) + f"\n\nstray alive during round 2: {alive}", c2, 5.5)
    frames += _term_card("3. exit 2: a row failed verify", "scripts/run_round.sh", tail(o2, 3), k2, 4.0)
    frames += _term_card("4. exit 3: incomplete jobs, re-run", "scripts/run_round.sh", tail(o3, 3), k3, 4.0)
    frames += _term_card("5. exit 4: suite crashed, no summary", "scripts/run_round.sh", tail(o4, 3, keys=("crash", "suite", "Summary", "no ")), k4, 4.0)
    assert 10 <= len(frames) / FPS <= 40, len(frames) / FPS
    return frames


def suite_memory(work: Path) -> Frames:
    import shutil

    demo = work / "sm"
    demo.mkdir()
    shutil.copy(ROOT / "suites" / "example.toml", demo / "example.toml")

    def rows() -> str:
        out = []
        for p in sorted((demo / "results").glob("*.json")):
            if p.name in ("index.json", "gate.json"):
                continue
            d = json.loads(p.read_text())
            am = (d.get("provenance") or {}).get("attempt_memory")
            if am is None:
                am = d.get("attempt_memory")
            out.append(f"{d['task']:<17} attempt_memory={str(am).lower():<5} {p.name[-13:-5]}")
        return "\n".join(out)

    o1, c1 = _suite_cli(demo, "suite", "example.toml")
    r1 = rows()
    o2, c2 = _suite_cli(demo, "suite", "example.toml", "--no-attempt-memory")
    r2 = rows()
    o3, c3 = _suite_cli(demo, "suite", "example.toml")
    o4, c4 = _suite_cli(demo, "suite", "example.toml", "--no-attempt-memory")
    assert "SKIPPED" in o3 and "SKIPPED" in o4 and "SKIPPED" not in o2, (o2, o3, o4)
    assert "attempt_memory=true" in r2 and "attempt_memory=false" in r2, r2
    keep = lambda o: "\n".join(ln[:72] for ln in o.splitlines() if "unsolved" in ln or "SKIPPED" in ln)  # noqa: E731
    frames = card("suite --no-attempt-memory (ablation)", [
        "Attempt memory (fork-from-best + LESSONS.md) is on by",
        "default. To measure what it is worth, run the same suite",
        "with and without it:",
        "",
        "  robocoder suite example.toml",
        "  robocoder suite example.toml --no-attempt-memory",
        "",
        "Each arm is recorded in the result; a resume only reuses",
        "results from the SAME arm.",
    ], 6.0, size=16)
    frames += _term_card("1. default arm", "robocoder suite example.toml", keep(o1), c1, 4.0)
    frames += _term_card("2. ablation arm: runs again, not skipped", "robocoder suite example.toml --no-attempt-memory", keep(o2), c2, 5.0)
    frames += _term_card("3. the two result rows per task", "results/*.json -> attempt_memory", r2, None, 6.0)
    frames += _term_card("4. resume each arm: both skipped", "robocoder suite example.toml  (and --no-attempt-memory)", keep(o3) + "\n--\n" + keep(o4), None, 6.0)
    frames += card("Why it matters", [
        "Two arms, one suite: you can attribute a score change",
        "to attempt memory, and a resume never mixes the arms.",
        "(fork-from-best.mp4 covers the feature itself.)",
    ], 4.0, GOOD)
    assert 10 <= len(frames) / FPS <= 40
    return frames


_WEB_CAP = r'''
import { createRequire } from "node:module";
import { spawn } from "node:child_process";
import { resolve, join } from "node:path";
const [root, outdir, modsDir] = process.argv.slice(2);
const { chromium } = createRequire(resolve(modsDir, "package.json"))("@playwright/test");
const python = process.env.ROBOCODER_PYTHON || "python3";
const proc = spawn(python, [resolve(root, "web/tests/support/scripted_serve.py"), "slow"], { env: { ...process.env, PYTHONPATH: root }, stdio: ["ignore", "pipe", "pipe"] });
const origin = await new Promise((ok, fail) => {
  let out = ""; const t = setTimeout(() => fail(new Error("no start " + out)), 30000);
  for (const s of [proc.stdout, proc.stderr]) s.on("data", (d) => { out += d; const m = out.match(/http:\/\/127\.0\.0\.1:\d+/); if (m) { clearTimeout(t); ok(m[0]); } });
});
const b = await chromium.launch({ channel: "chrome" });
try {
  const data = encodeURIComponent("/web/fixtures/workbench.json");
  const page = await (await b.newContext({ viewport: { width: 1440, height: 900 } })).newPage();
  await page.goto(`${origin}/web/index.html?data=${data}#/new`);
  await page.locator("#nr-task").selectOption("cartpole_balance");
  await page.locator("#nr-provider").selectOption("anthropic");
  await page.locator("#nr-model").fill("claude-test-1");
  await page.locator("#nr-attempts").fill("5");
  await page.locator("#nr-key").fill("sk-ant-test-0123456789abcdefghij");
  await page.screenshot({ path: join(outdir, "w1_form.png") });
  await page.locator("#nr-start").click();
  await page.locator("#strip a[aria-label^='Attempt 1, failed']").waitFor({ timeout: 60000 });
  await page.screenshot({ path: join(outdir, "w2_live.png") });
  await page.reload();
  await page.locator("#live").waitFor({ timeout: 15000 });
  await page.locator("#strip a[aria-label^='Attempt 1, failed']").waitFor();
  await page.screenshot({ path: join(outdir, "w3_reattached.png") });
  await page.locator("#btn-stop").click();
  await page.locator("#runcard .line", { hasText: "was stopped" }).waitFor({ timeout: 90000 });
  await page.screenshot({ path: join(outdir, "w4_stopped.png") });
  await page.goto(`${origin}/web/index.html?data=${data}#/run/wb-claude-cartpole?a=1`);
  await page.locator("#strip a[aria-current=step]").waitFor();
  await page.screenshot({ path: join(outdir, "w5_explain.png") });
  const ph = await (await b.newContext({ viewport: { width: 390, height: 844 } })).newPage();
  await ph.goto(`${origin}/web/index.html#/leaderboard`);
  await ph.locator("#agents tbody tr").first().waitFor();
  const box = ph.locator("#agents").locator("xpath=ancestor::*[contains(@class,'scroller')][1]");
  const m = await box.evaluate((e) => ({ sw: e.scrollWidth, cw: e.clientWidth }));
  const info = { ...m, page: await ph.evaluate(() => document.documentElement.scrollWidth) };
  for (let i = 0; i <= 6; i++) {
    await box.evaluate((e, f) => { e.scrollLeft = (e.scrollWidth - e.clientWidth) * f; }, i / 6);
    await ph.waitForTimeout(80);
    await ph.screenshot({ path: join(outdir, `m${i}.png`) });
  }
  info.pageScrollX = await ph.evaluate(() => window.scrollX);
  console.log(JSON.stringify(info));
} finally { await b.close(); proc.kill(); }
'''
_WEB_SHOTS: dict = {}


def _web_shots() -> tuple[Path, dict]:
    """Real Chrome captures against the scripted `robocoder serve` (web/tests/support/scripted_serve.py); cached per process."""
    if _WEB_SHOTS:
        return _WEB_SHOTS["dir"], _WEB_SHOTS["info"]
    mods = next((p for p in (ROOT / "web", Path("/workspace/robocoder/web")) if (p / "node_modules").is_dir()), None)
    if mods is None:
        raise RuntimeError("no web/node_modules (run `npm ci` in web/)")
    d = Path(tempfile.mkdtemp(prefix="webshots_"))
    (d / "cap.mjs").write_text(_WEB_CAP)
    env = dict(os.environ, ROBOCODER_PYTHON=os.environ.get("ROBOCODER_PYTHON", sys.executable))
    r = subprocess.run(["node", str(d / "cap.mjs"), str(ROOT), str(d), str(mods)], capture_output=True, text=True, env=env, timeout=300)
    if r.returncode:
        raise RuntimeError(f"web capture failed:\n{r.stdout}\n{r.stderr[-1200:]}")
    _WEB_SHOTS.update(dir=d, info=json.loads(r.stdout.strip().splitlines()[-1]))
    return d, _WEB_SHOTS["info"]


def _full_shot(path: Path, caption: str, color, seconds: float) -> Frames:
    assert ImageDraw.Draw(Image.new("RGB", (W, H))).textbbox((16, 0), caption, font=font(16))[2] <= W - 12, caption
    img = Image.new("RGB", (W, H), BG)
    raw = Image.open(path).convert("RGB")
    h = H - 36
    r = raw.resize((int(raw.width * h / raw.height), h), Image.LANCZOS)
    img.paste(r, ((W - r.width) // 2, 0))
    ImageDraw.Draw(img).text((16, H - 28), caption, fill=color, font=font(16))
    return [np.asarray(img)] * round(seconds * FPS)


def workbench_followups(work: Path) -> Frames:
    d, _ = _web_shots()
    frames = card("Workbench follow-ups", [
        "1. A live run survives a page reload: the Run screen",
        "   re-attaches to it (the server reports active_run_id)",
        "   and replays the attempts it missed.",
        "2. Each failed attempt gets a plain-English explanation",
        "   and a held-out seed count.",
        "",
        "Real Chrome against a real `robocoder serve` with a",
        "scripted model, so no API key or network is used.",
    ], 6.0, size=16)
    frames += _full_shot(d / "w1_form.png", "New run form: task, provider, model, attempts, key", ACCENT, 4.0)
    frames += _full_shot(d / "w2_live.png", "Run started: attempt 1 failed, attempt 2 running", ACCENT, 4.0)
    frames += _full_shot(d / "w3_reattached.png", "After a page reload: the live run is back, attempt 1 kept", GOOD, 5.5)
    frames += _full_shot(d / "w4_stopped.png", "Stop still works after the reload: run was stopped", GOOD, 4.0)
    frames += _full_shot(d / "w5_explain.png", "A failed attempt: why it failed, in plain English", GOOD, 6.0)
    frames += card("Why it matters", [
        "A refresh no longer orphans a paid run, and a failed",
        "attempt says what went wrong without reading logs.",
    ], 3.5, GOOD)
    assert all(f.std() > 5 for f in frames[:: FPS]), "blank frame"
    assert 10 <= len(frames) / FPS <= 40
    return frames


def web_mobile(work: Path) -> Frames:
    d, info = _web_shots()
    assert info["sw"] > info["cw"] and info["page"] <= 391 and info["pageScrollX"] == 0, info
    frames: Frames = []
    full = Image.open(d / "m0.png").convert("RGB")
    img = Image.new("RGB", (W, H), BG)
    s = full.resize((int(full.width * H / full.height), H), Image.LANCZOS)
    img.paste(s, (16, 0))
    dr = ImageDraw.Draw(img)
    x = 16 + s.width + 24
    dr.text((x, 24), "Leaderboard at 390 px", fill=ACCENT, font=font(22))
    for i, ln in enumerate(["Before (#102): the Agents table", "was wider than the phone, so the", "whole page scrolled sideways.", "",
                            "Now the table scrolls inside its", "own box; the page stays put.", "",
                            f"table {info['sw']} px in a {info['cw']} px box", f"page width {info['page']} px"]):
        dr.text((x, 74 + i * 24), ln, fill=FG, font=font(16))
    frames += [np.asarray(img)] * round(6.0 * FPS)
    order = [0, 1, 2, 3, 4, 5, 6, 5, 4, 3, 2, 1, 0]
    for k in order:
        raw = Image.open(d / f"m{k}.png").convert("RGB").crop((0, 480, 390, 710))
        r = raw.resize((int(raw.width * 1.4), int(raw.height * 1.4)), Image.LANCZOS)
        im = Image.new("RGB", (W, H), BG)
        im.paste(r, ((W - r.width) // 2, 4))
        ImageDraw.Draw(im).text((16, H - 30), f"scrolling the Agents box: page scrollX stays {info['pageScrollX']}", fill=GOOD, font=font(16))
        frames += [np.asarray(im)] * 4
    frames += card("Why it matters", [
        "On a phone, a page that scrolls sideways hides the",
        "leaderboard's header and buttons. Wide tables now scroll",
        "inside their own box, and a Playwright test pins it.",
    ], 4.0, GOOD)
    assert all(f.std() > 5 for f in frames[:: FPS]), "blank frame"
    assert 10 <= len(frames) / FPS <= 40, len(frames) / FPS
    return frames


FEATURES = {
    "egress": egress,
    "spec-draft": spec_draft_video,
    "workbench": workbench,
    "serve": serve_video,
    "serve-run-flow": serve_run_flow,
    "viewer-chain-verify": viewer_chain_verify,
    "scoring-integrity": scoring_integrity,
    "feedback_loop": feedback_loop,
    "task_suite": task_suite,
    "sandbox": sandbox,
    "episode_report": episode_report,
    "leaderboard": leaderboard,
    "heldout_seeds": heldout_seeds_video,
    "jail": jail,
    "task-versioning": task_versioning,
    "safety-envelope": safety_envelope,
    "multi-trial": multi_trial,
    "so101": so101_reach,
    "so101_pick_place": so101_pick_place,
    "safety-envelope-2": safety_envelope_2,
    "adapters": adapters,
    "deterministic-replay": deterministic_replay,
    "cost-per-success": cost_per_success,
    "anti-cheat": anti_cheat,
    "domain-randomization": domain_randomization,
    "partial-credit": partial_credit,
    "pinned-env": pinned_env,
    "errored-attempts": errored_attempts,
    "suite-resume": suite_resume,
    "heldout-rotation": heldout_rotation,
    "grader-audit": grader_audit,
    "leak-audit": leak_audit,
    "task-ladder": task_ladder,

    "custom-spec-randomization": custom_spec_randomization,
    "failure-feedback": failure_feedback,
    "event-frames": event_frames,
    "verify": verify_cert,
    "regrade_verify": regrade_verify,
    "attempt-explanation": attempt_explanation,
    "fork-from-best": fork_from_best,
    "verifyforge": verify_forge,
    "verifyharden": verify_harden,
    "qasweep": qa_sweep,
    "scrubfix": scrub_fix,
    "anticheatverdict": anticheat_verdict,
    "egresshard": egress_hardening,
    "agenterr": agent_error,
    "roundtests": round_tests,
    "suitemem": suite_memory,
    "workbench2": workbench_followups,
    "webmobile": web_mobile,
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
