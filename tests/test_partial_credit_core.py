from __future__ import annotations

import json
import math
from dataclasses import asdict, replace
from pathlib import Path
from typing import Sequence

import pytest

from robocoder import episode as episode_mod
from robocoder import heldout as heldout_mod
from robocoder import loop as loop_mod
from robocoder import regrade as regrade_mod
from robocoder.agents.base import AgentCallResult
from robocoder.backend import FakeBackend
from robocoder.episode import evaluate, report_markdown, run_episode
from robocoder.heldout import evaluate_heldout, evaluate_heldout_scored
from robocoder.leaderboard import render_markdown, tables
from robocoder.loop import save_result, solve
from robocoder.regrade import regrade_results
from robocoder.tasks import get_task
from robocoder.types import (
    AttemptRecord,
    EpisodeReport,
    RunResult,
    Sample,
    SeedResult,
    TaskSpec,
    Verdict,
)
from tests.test_t7_mean_trials import _run_web_leaderboard


def _fake_task(
    tmp_path: Path,
    *,
    name: str = "fake_task",
    pass_at_step: int | None = None,
    progress=None,
    time_limit: float = 0.2,
    control_hz: int = 10,
    version: int = 1,
    with_safety: bool = False,
) -> TaskSpec:
    task_dir = tmp_path / f"task_{name}"
    task_dir.mkdir(parents=True, exist_ok=True)
    xml_path = task_dir / "scene.xml"
    xml_path.write_text("<mujoco/>")
    readme_path = task_dir / "README.md"
    readme_path.write_text(f"# {name}\n")
    ref_path = task_dir / "reference_controller.py"
    ref_path.write_text("def control(obs, t):\n    return [0.0]\n")
    if with_safety:
        (task_dir / "safety.toml").write_text(
            'mode = "clamp"\n'
            'control = "effort"\n'
            "torque_max = [1.0]\n"
            "qd_max = 10.0\n"
            "watchdog_s = 1.0\n"
        )

    def check(history: Sequence[Sample]) -> Verdict:
        if pass_at_step is not None and len(history) - 1 >= pass_at_step:
            return Verdict("passed", None, "passed", {"steps": float(len(history) - 1)})
        if history[-1].t >= time_limit - 1e-9:
            return Verdict("failed", "timeout", "did not finish", {"steps": float(len(history) - 1)})
        return Verdict("running", None, "", {})

    return TaskSpec(
        name=name,
        difficulty="easy",
        goal="fake goal",
        xml_path=xml_path,
        readme_path=readme_path,
        reference_path=ref_path,
        control_hz=control_hz,
        time_limit=time_limit,
        action_dim=1,
        action_range=(-1.0, 1.0),
        reset=lambda m, d, rng: None,
        observe=lambda m, d: {"x": 0.0},
        apply=lambda m, d, a: None,
        check=check,
        progress=progress,
        version=version,
    )


def _write_ctrl(tmp_path: Path, name: str, body: str) -> Path:
    p = tmp_path / name
    p.write_text(body)
    return p


class _ScriptedAgent:
    name = "scripted_test"
    model = "default"
    jail = "none"

    def __init__(self, codes: list[str], *, fail_calls: int = 0) -> None:
        self.codes = list(codes)
        self.fail_calls = fail_calls
        self.feedback: list[str] = []
        self.calls = 0

    def write_controller(self, workdir: Path, prompt: str) -> AgentCallResult:
        self.feedback.append((workdir / "FEEDBACK.md").read_text())
        self.calls += 1
        log = workdir / "agent.log"
        if self.calls <= self.fail_calls:
            log.write_text("rate limit exceeded")
            return AgentCallResult(ok=False, seconds=0.1, log_path=log)
        idx = min(self.calls - self.fail_calls - 1, len(self.codes) - 1)
        (workdir / "controller.py").write_text(self.codes[idx])
        log.write_text("ok")
        return AgentCallResult(ok=True, seconds=0.1, log_path=log)


# ---------------------------------------------------------------------------
# 1. Episode & report scoring rules
# ---------------------------------------------------------------------------


def test_seed_score_none_when_no_progress(tmp_path: Path) -> None:
    task = _fake_task(tmp_path, pass_at_step=1, progress=None)
    ctrl = _write_ctrl(tmp_path, "c.py", "def control(obs, t):\n    return [0.0]\n")
    res = run_episode(task, ctrl, 0, render=False, out_dir=tmp_path / "ep", backend=FakeBackend(1))
    assert res.passed is True
    assert res.score is None

    report = EpisodeReport(
        task=task.name,
        controller_sha256="aa" * 32,
        passed=True,
        seeds=[res],
        wall_seconds=0.1,
        isolation="test",
        score=None,
    )
    assert "partial credit" not in report_markdown(report)


def test_passed_episode_scores_exactly_one(tmp_path: Path) -> None:
    # Even if progress() returns 0.42 on a passed episode, harness forces 1.0 (rule a).
    task = _fake_task(tmp_path, pass_at_step=1, progress=lambda h: 0.42)
    ctrl = _write_ctrl(tmp_path, "c.py", "def control(obs, t):\n    return [0.0]\n")
    res = run_episode(task, ctrl, 0, render=False, out_dir=tmp_path / "ep", backend=FakeBackend(1))
    assert res.passed is True
    assert res.score == 1.0


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        (0.62, 0.62),
        (0.0, 0.0),
        (0.99, 0.99),
        (1.0, 0.99),      # non-passing strictly < 1.0, capped at 0.99 (rule b)
        (1.5, 0.99),      # > 1 clamped to 0.99
        (-0.3, 0.0),      # < 0 clamped to 0.0
        (float("nan"), 0.0),
        (float("inf"), 0.0),
        (float("-inf"), 0.0),
    ],
)
def test_failed_episode_clamped_to_0_99(tmp_path: Path, raw: float, expected: float) -> None:
    task = _fake_task(tmp_path, pass_at_step=None, progress=lambda h: raw)
    ctrl = _write_ctrl(tmp_path, "c.py", "def control(obs, t):\n    return [0.0]\n")
    res = run_episode(task, ctrl, 0, render=False, out_dir=tmp_path / "ep", backend=FakeBackend(1))
    assert res.passed is False
    assert res.score == pytest.approx(expected)
    assert res.score < 1.0


@pytest.mark.parametrize(
    ("body", "expected_reason"),
    [
        ("def control(obs, t):\n    raise RuntimeError('boom')\n", "controller_exception"),
        ("def control(obs, t):\n    return [float('nan')]\n", "bad_action"),
        ("import time\ndef control(obs, t):\n    time.sleep(1.0)\n    return [0.0]\n", "step_timeout"),
    ],
)
def test_controller_crash_nonfinite_timeout_scores_zero(
    tmp_path: Path, body: str, expected_reason: str
) -> None:
    task = _fake_task(tmp_path, pass_at_step=None, progress=lambda h: 0.95)
    ctrl = _write_ctrl(tmp_path, "bad.py", body)
    res = run_episode(task, ctrl, 0, render=False, out_dir=tmp_path / "ep", backend=FakeBackend(1))
    assert res.passed is False
    assert res.failure_reason == expected_reason
    assert res.score == 0.0


def test_safety_trip_scores_zero(tmp_path: Path) -> None:
    task = _fake_task(tmp_path, pass_at_step=None, progress=lambda h: 0.95, with_safety=True)
    # Non-finite action trips safety_nonfinite when safety envelope is enabled
    ctrl = _write_ctrl(tmp_path, "nan_ctrl.py", "def control(obs, t):\n    return [float('nan')]\n")
    res = run_episode(task, ctrl, 0, render=False, out_dir=tmp_path / "ep", backend=FakeBackend(1))
    assert res.passed is False
    assert res.failure_reason == "safety_nonfinite"
    assert res.score == 0.0


def test_episode_report_mean_score_cap_and_markdown(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # Seed 0 returns 0.4, seed 1 returns 0.8 -> mean 0.6
    seed_scores = {0: 0.4, 1: 0.8}

    def obs_fn(b: FakeBackend):
        return {"x": 0.0}

    # Use seed-specific progress via task.reset or a closure recording seed
    current_seed = {"s": 0}

    class _SeedBackend(FakeBackend):
        def reset(self, seed: int) -> None:
            current_seed["s"] = seed
            super().reset(seed)

        def observe(self):
            return {"seed": float(current_seed["s"])}

    task = _fake_task(
        tmp_path,
        pass_at_step=None,
        progress=lambda h: seed_scores[int(h[-1].obs["seed"])],
    )
    ctrl = _write_ctrl(tmp_path, "c.py", "def control(obs, t):\n    return [0.0]\n")
    monkeypatch.setattr(episode_mod, "MujocoBackend", lambda t: _SeedBackend(1))

    report = evaluate(task, ctrl, [0, 1], tmp_path / "eval_out", render=False)
    assert report.passed is False
    assert [s.score for s in report.seeds] == [pytest.approx(0.4), pytest.approx(0.8)]
    assert report.score == pytest.approx(0.6)

    md = report_markdown(report)
    assert "partial credit 0.60 (pass/fail is what counts)" in md

    # Round-trip JSON
    reloaded = EpisodeReport.from_json((tmp_path / "eval_out" / "report.json").read_text())
    assert reloaded == report

    # Failed report where 2 seeds pass (1.0, 1.0) and 1 fails (0.99): mean 0.9967 must be capped at 0.99
    def check_seed2_fails(history: Sequence[Sample]) -> Verdict:
        s = int(history[-1].obs["seed"])
        if s in (0, 1):
            return Verdict("passed", None, "ok", {})
        if history[-1].t >= task.time_limit - 1e-9:
            return Verdict("failed", "timeout", "missed", {})
        return Verdict("running", None, "", {})

    near_task = replace(task, check=check_seed2_fails, progress=lambda h: 0.99)
    near_report = evaluate(near_task, ctrl, [0, 1, 2], tmp_path / "eval_near", render=False)
    assert near_report.passed is False
    assert near_report.score == pytest.approx(0.99)
    assert "partial credit 0.99 (pass/fail is what counts)" in report_markdown(near_report)


# ---------------------------------------------------------------------------
# 2. Old JSON backwards compatibility
# ---------------------------------------------------------------------------


def test_old_json_without_score_still_loads() -> None:
    old_report = {
        "task": "cartpole_balance",
        "controller_sha256": "ab" * 32,
        "passed": False,
        "seeds": [
            {
                "seed": 0,
                "passed": False,
                "failure_reason": "pole_fell",
                "message": "fell",
                "metrics": {"max_angle": 0.5},
                "sim_time": 1.0,
                "steps": 50,
            }
        ],
        "wall_seconds": 0.5,
        "isolation": "audit_hook",
    }
    rep = EpisodeReport.from_json(json.dumps(old_report))
    assert rep.score is None
    assert rep.seeds[0].score is None

    old_run = {
        "agent": "claude",
        "model": "default",
        "task": "cartpole_balance",
        "solved": False,
        "attempts_used": 1,
        "attempts": [
            {
                "attempt": 1,
                "passed": False,
                "failure_reasons": ["pole_fell"],
                "agent_seconds": 1.0,
                "eval_seconds": 1.0,
            }
        ],
        "total_wall_seconds": 2.0,
        "started_at": "2026-01-01T00:00:00+00:00",
        "harness_version": "0.1.0",
        "git_commit": None,
        "run_id": "old001",
    }
    run = RunResult.from_json(json.dumps(old_run))
    assert run.score is None
    assert run.attempts[0].score is None

    for bad in ("0.5", True):
        with pytest.raises(ValueError):
            RunResult.from_json(json.dumps({**old_run, "score": bad}))


# ---------------------------------------------------------------------------
# 3. Held-out & Loop scoring (AttemptRecord.score, RunResult.score)
# ---------------------------------------------------------------------------


def test_evaluate_heldout_compat_and_scored(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    current_seed = {"s": 0}

    class _SeedBackend(FakeBackend):
        def reset(self, seed: int) -> None:
            current_seed["s"] = seed
            super().reset(seed)

        def observe(self):
            return {"seed": float(current_seed["s"])}

    def check_even(history: Sequence[Sample]) -> Verdict:
        s = int(history[-1].obs["seed"])
        if s % 2 == 0:
            return Verdict("passed", None, "ok", {})
        if history[-1].t >= 0.2 - 1e-9:
            return Verdict("failed", "odd", "odd seed", {})
        return Verdict("running", None, "", {})

    task = _fake_task(tmp_path, name="ho_task", progress=lambda h: 0.4)
    task = replace(task, check=check_even)
    ctrl = _write_ctrl(tmp_path, "c.py", "def control(obs, t):\n    return [0.0]\n")
    monkeypatch.setattr(episode_mod, "MujocoBackend", lambda t: _SeedBackend(1))
    monkeypatch.setattr(heldout_mod, "DEFAULT_HELDOUT", [1000, 1001, 1002, 1003])

    cfg = heldout_mod.resolve_heldout_config(salt="")
    failed, total = evaluate_heldout(task, ctrl, config=cfg)
    assert (failed, total) == (2, 4)

    scored = evaluate_heldout_scored(task, ctrl, config=cfg)
    assert scored.failed == 2
    assert scored.total == 4
    # 2 seeds passed (1.0), 2 failed (0.4) -> mean = 0.7
    assert scored.mean_score == pytest.approx(0.7)


def test_solve_scores_solved_overfit_near_pass_unsolved_and_incomplete(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    current_seed = {"s": 0}

    class _SeedBackend(FakeBackend):
        def reset(self, seed: int) -> None:
            current_seed["s"] = seed
            super().reset(seed)

        def observe(self):
            return {"seed": float(current_seed["s"])}

    monkeypatch.setattr(episode_mod, "MujocoBackend", lambda t: _SeedBackend(1))
    monkeypatch.setattr(heldout_mod, "DEFAULT_HELDOUT", [1000, 1001, 1002, 1003])
    monkeypatch.delenv(heldout_mod.SALT_ENV_VAR, raising=False)
    monkeypatch.chdir(tmp_path)

    ctrl_code = "def control(obs, t):\n    return [0.0]\n"

    # (a) Solved attempt scores 1.0
    solved_task = _fake_task(tmp_path, name="t_solved", pass_at_step=0, progress=lambda h: 0.1)
    run_solved = solve(solved_task, _ScriptedAgent([ctrl_code]), 1, tmp_path / "r1", render=False)
    assert run_solved.solved is True
    assert run_solved.attempts[0].score == 1.0
    assert run_solved.score == 1.0

    # (b) Overfit: passes visible seeds [0,1,2] (score 1.0), fails all 4 held-out (score 0.0)
    # Mean over ALL 7 seeds evaluated = 3 / 7
    def check_vis_only(history: Sequence[Sample]) -> Verdict:
        s = int(history[-1].obs["seed"])
        if s in (0, 1, 2):
            return Verdict("passed", None, "ok", {})
        if history[-1].t >= 0.2 - 1e-9:
            return Verdict("failed", "overfit", "missed heldout", {})
        return Verdict("running", None, "", {})

    overfit_task = replace(_fake_task(tmp_path, name="t_ovf", progress=lambda h: 0.0), check=check_vis_only)
    run_ovf = solve(overfit_task, _ScriptedAgent([ctrl_code]), 1, tmp_path / "r2", render=False)
    assert run_ovf.solved is False
    assert run_ovf.attempts[0].heldout_passed is False
    assert run_ovf.attempts[0].score == pytest.approx(3 / 7)
    assert run_ovf.score == pytest.approx(3 / 7)

    # (c) Near-pass held-out: passes 3 visible + 3 of 4 held-out, 1 held-out fails with 0.99
    # Raw mean = (3 + 3 + 0.99) / 7 = 0.99857 -> capped at 0.99
    def check_one_ho_fails(history: Sequence[Sample]) -> Verdict:
        s = int(history[-1].obs["seed"])
        if s != 1003:
            return Verdict("passed", None, "ok", {})
        if history[-1].t >= 0.2 - 1e-9:
            return Verdict("failed", "one_miss", "missed 1003", {})
        return Verdict("running", None, "", {})

    near_task = replace(_fake_task(tmp_path, name="t_near", progress=lambda h: 0.99), check=check_one_ho_fails)
    run_near = solve(near_task, _ScriptedAgent([ctrl_code]), 1, tmp_path / "r3", render=False)
    assert run_near.solved is False
    assert run_near.attempts[0].score == pytest.approx(0.99)
    assert run_near.score == pytest.approx(0.99)

    # (d) Unsolved visible (2 attempts): FEEDBACK.md includes partial credit line; RunResult.score = final attempt
    fail_task = _fake_task(tmp_path, name="t_fail", pass_at_step=None, progress=lambda h: 0.62)
    agent2 = _ScriptedAgent([ctrl_code, ctrl_code])
    run_fail = solve(fail_task, agent2, 2, tmp_path / "r4", render=False)
    assert run_fail.solved is False
    assert run_fail.attempts[0].score == pytest.approx(0.62)
    assert run_fail.score == pytest.approx(0.62)
    assert "partial credit 0.62 (pass/fail is what counts)" in agent2.feedback[1]

    # (e) Incomplete run with 0 attempts -> RunResult.score is None
    run_inc = solve(fail_task, _ScriptedAgent([ctrl_code], fail_calls=1), 2, tmp_path / "r5", render=False)
    assert run_inc.stopped_reason == "agent_limit"
    assert run_inc.attempts_used == 0
    assert run_inc.score is None

    # (f) Task without progress() -> scores stay None
    no_prog_task = _fake_task(tmp_path, name="t_noprog", pass_at_step=0, progress=None)
    run_np = solve(no_prog_task, _ScriptedAgent([ctrl_code]), 1, tmp_path / "r6", render=False)
    assert run_np.solved is True
    assert run_np.attempts[0].score is None
    assert run_np.score is None


# ---------------------------------------------------------------------------
# 4. Regrade fills in scores and preserves old score in regrades history
# ---------------------------------------------------------------------------


def test_regrade_fills_in_scores_and_tracks_history(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    current_seed = {"s": 0}

    class _SeedBackend(FakeBackend):
        def reset(self, seed: int) -> None:
            current_seed["s"] = seed
            super().reset(seed)

        def observe(self):
            return {"seed": float(current_seed["s"])}

    monkeypatch.setattr(episode_mod, "MujocoBackend", lambda t: _SeedBackend(1))
    monkeypatch.setattr(heldout_mod, "DEFAULT_HELDOUT", [1000, 1001])
    monkeypatch.delenv(heldout_mod.SALT_ENV_VAR, raising=False)

    task_v2 = _fake_task(tmp_path, name="rg_task", pass_at_step=None, progress=lambda h: 0.55, version=2)
    monkeypatch.setitem(regrade_mod.TASKS, "rg_task", task_v2)

    results_dir = tmp_path / "results"
    code = "def control(obs, t):\n    return [0.0]\n"
    old_run = RunResult(
        agent="claude",
        model="default",
        task="rg_task",
        solved=False,
        attempts_used=1,
        attempts=[AttemptRecord(1, False, ["timeout"], 1.0, 1.0, controller_code=code)],
        total_wall_seconds=2.0,
        started_at="2026-01-01T00:00:00+00:00",
        harness_version="0.1.0",
        git_commit=None,
        run_id="rg001",
        task_version=1,
        task_hash="0" * 64,
        score=None,
    )
    path = save_result(old_run, code, results_dir)

    summary = regrade_results(results_dir)
    assert summary.regraded == 1
    after1 = RunResult.from_json(path.read_text())
    assert after1.score == pytest.approx(0.55)
    assert after1.regrades[-1]["previous"]["score"] is None
    assert after1.regrades[-1]["new"]["score"] == pytest.approx(0.55)

    # Second regrade under v3 with different progress moves 0.55 into previous.score
    task_v3 = replace(task_v2, progress=lambda h: 0.77, version=3)
    # Touch readme so task_hash changes
    task_v3.readme_path.write_text("# rg_task v3\n")
    monkeypatch.setitem(regrade_mod.TASKS, "rg_task", task_v3)

    summary2 = regrade_results(results_dir)
    assert summary2.regraded == 1
    after2 = RunResult.from_json(path.read_text())
    assert after2.score == pytest.approx(0.77)
    assert len(after2.regrades) == 2
    assert after2.regrades[-1]["previous"]["score"] == pytest.approx(0.55)
    assert after2.regrades[-1]["new"]["score"] == pytest.approx(0.77)


# ---------------------------------------------------------------------------
# 5. Leaderboard aggregation & Python / web/app.js parity
# ---------------------------------------------------------------------------


def _mk_scored_run(
    agent: str,
    task: str,
    solved: bool,
    run_id: str,
    *,
    score: float | None = None,
    stopped_reason: str | None = None,
    heldout_pass_rate: float | None = None,
    model: str = "default",
) -> RunResult:
    att = AttemptRecord(
        attempt=1,
        passed=solved,
        failure_reasons=[] if solved else ["timeout"],
        agent_seconds=1.0,
        eval_seconds=1.0,
        score=score,
        heldout_passed=None if heldout_pass_rate is None else heldout_pass_rate == 1.0,
        heldout_pass_rate=heldout_pass_rate,
    )
    return RunResult(
        agent=agent,
        model=model,
        task=task,
        solved=solved,
        attempts_used=0 if stopped_reason else 1,
        attempts=[] if stopped_reason else [att],
        total_wall_seconds=10.0,
        started_at="2026-01-01T00:00:00+00:00",
        harness_version="0.1.0",
        git_commit=None,
        run_id=run_id,
        heldout_passed=None if heldout_pass_rate is None else heldout_pass_rate == 1.0,
        heldout_pass_rate=heldout_pass_rate,
        stopped_reason=stopped_reason,
        score=score,
    )


def test_leaderboard_partial_credit_column_aggregation_and_parity() -> None:
    runs = [
        # winner: 1/2 pass rate (50%), partial credit: t1 mean=(1.0+0.2)/2=0.6, t2=0.4 -> mean=0.5 -> 50%
        _mk_scored_run("winner", "t1", True, "w1", score=1.0, heldout_pass_rate=1.0),
        _mk_scored_run("winner", "t1", False, "w2", score=0.2),
        # incomplete trial with high score must be ignored
        _mk_scored_run("winner", "t1", False, "w3", score=0.99, stopped_reason="agent_limit"),
        _mk_scored_run("winner", "t2", False, "w4", score=0.4),
        # high_partial: 0% pass rate, 90% partial credit -> MUST still rank BELOW winner!
        _mk_scored_run("high_partial", "t1", False, "hp1", score=0.90),
        _mk_scored_run("high_partial", "t2", False, "hp2", score=0.90),
        # unscored: no scored trials -> "-"
        _mk_scored_run("unscored", "t1", True, "u1", score=None, heldout_pass_rate=1.0),
        # mixed_unscored: t1 has one scored (0.505 -> 51% half-up) and one unscored (ignored); t2 unscored only
        _mk_scored_run("mixed_tie", "t1", False, "mt1", score=0.505),
        _mk_scored_run("mixed_tie", "t1", False, "mt2", score=None),
        _mk_scored_run("mixed_tie", "t2", False, "mt3", score=None),
        # task_weighted: t1 has 3 trials at 0.2, t2 has 1 trial at 0.8 -> equal task weight (0.2+0.8)/2 = 50%, not 35%
        _mk_scored_run("task_weighted", "t1", False, "tw1", score=0.2),
        _mk_scored_run("task_weighted", "t1", False, "tw2", score=0.2),
        _mk_scored_run("task_weighted", "t1", False, "tw3", score=0.2),
        _mk_scored_run("task_weighted", "t2", False, "tw4", score=0.8),
    ]

    overall, matrix = tables(runs)
    header = overall[0]
    ho_idx = header.index("held-out pass rate")
    assert header[ho_idx + 1] == "partial credit"

    by_agent = {row[0]: row for row in overall[1]}
    pc_idx = ho_idx + 1
    assert by_agent["unscored"][pc_idx] == "-"
    assert by_agent["winner"][pc_idx] == "50%"
    assert by_agent["high_partial"][pc_idx] == "90%"
    assert by_agent["mixed_tie"][pc_idx] == "51%"
    assert by_agent["task_weighted"][pc_idx] == "50%"

    # Ranking stays headline pass rate (unscored 100% > winner 25% > 0% agents)
    order = [row[0] for row in overall[1]]
    assert order.index("unscored") < order.index("winner") < order.index("high_partial")

    md = render_markdown(overall, matrix)
    assert "| held-out pass rate | partial credit |" in md

    # Exact Python / web/app.js parity
    web = _run_web_leaderboard(runs)
    assert overall[1] == web["overall"]
    assert matrix[1] == web["matrix"]


def test_partial_credit_fixture_markdown_and_web_agree() -> None:
    fixture = Path(__file__).resolve().parents[1] / "web" / "fixtures" / "partial-credit.json"
    raw = json.loads(fixture.read_text())
    for d in raw:
        d.pop("fixture", None)
    runs = [RunResult.from_json(json.dumps(d)) for d in raw]
    overall, matrix = tables(runs)
    web = _run_web_leaderboard(runs)
    assert overall[1] == web["overall"]
    assert matrix[1] == web["matrix"]
    by_agent = {r[0]: r[12] for r in overall[1]}
    assert by_agent == {
        "unscored": "-",
        "winner": "50%",
        "high_partial": "90%",
        "mixed_tie": "51%",
        "incomplete_only": "-",
    }
