"""Fork-from-best + harness-written lessons (roadmap A3/A4, must-have 10)."""

from pathlib import Path

from robocoder.agents.base import AgentCallResult
from robocoder.chain import result_digest
from robocoder.loop import solve
from robocoder.memory import AttemptMemo, best_memo, build_lessons, rank_value
from robocoder.tasks import get_task
from robocoder.types import RunResult

OK = "def control(obs, t):\n    return [0.0]\n"      # fails, small partial credit
CRASH = "def control(obs, t):\n    raise RuntimeError('boom')\n"  # score 0.0


class Recorder:
    """Writes the given controllers in order and records what it was handed in each workdir."""

    name, model, jail = "fake", "m", "none"

    def __init__(self, codes):
        self.codes, self.seen = codes, []

    def write_controller(self, workdir: Path, prompt: str) -> AgentCallResult:
        i = len(self.seen)
        self.seen.append({
            "controller": (workdir / "controller.py").read_text(),
            "feedback": (workdir / "FEEDBACK.md").read_text(),
            "lessons": (workdir / "LESSONS.md").read_text() if (workdir / "LESSONS.md").exists() else None,
            "prompt": prompt,
        })
        (workdir / "controller.py").write_text(self.codes[min(i, len(self.codes) - 1)])
        (workdir / "agent.log").write_text("ok")
        return AgentCallResult(True, 0.0, workdir / "agent.log")


def _run(tmp_path, codes, n, **kw):
    agent = Recorder(codes)
    run = solve(get_task("cartpole_balance"), agent, n, tmp_path / "o", tmp_path / "res", render=False, **kw)
    return agent, run


def test_next_attempt_starts_from_best_not_latest(tmp_path):
    agent, run = _run(tmp_path, [OK, CRASH, CRASH], 3)
    assert [a.score for a in run.attempts][0] > 0 and run.attempts[1].score == 0.0
    assert agent.seen[2]["controller"] == OK            # attempt 3 forked from attempt 1, not the crashing attempt 2
    fb = agent.seen[2]["feedback"]
    assert "BEST attempt so far, attempt 1" in fb and "not your latest" in fb and "attempt 2" in fb
    assert "pole angle reached" in fb                    # feedback below is attempt 1's report, not the crash
    assert "controller_exception" not in fb.split("See LESSONS.md")[0].split("\n\n", 2)[-1]  # crash report is not the feedback


def test_without_memory_starts_from_latest_and_no_lessons(tmp_path):
    agent, run = _run(tmp_path, [OK, CRASH, CRASH], 3, attempt_memory=False)
    assert agent.seen[2]["controller"] == CRASH
    assert all(s["lessons"] is None for s in agent.seen)
    assert "BEST" not in agent.seen[2]["feedback"]
    assert run.provenance.attempt_memory is False


def test_lessons_file_content_and_determinism(tmp_path):
    agent, run = _run(tmp_path, [OK, CRASH, CRASH], 3)
    assert agent.seen[0]["lessons"] is None
    les = agent.seen[2]["lessons"]
    assert "Current best: attempt 1" in les and "(best)" in les
    assert "controller_exception" in les and "pole_fell" in les
    assert "scored below attempt 1" in les
    agent2, _ = _run(tmp_path / "again", [OK, CRASH, CRASH], 3)
    assert agent2.seen[2]["lessons"] == les             # deterministic


def test_provenance_records_flag_and_digest_covers_it(tmp_path):
    _, on = _run(tmp_path / "a", [OK], 1)
    _, off = _run(tmp_path / "b", [OK], 1, attempt_memory=False)
    assert on.provenance.attempt_memory is True and off.provenance.attempt_memory is False
    again = RunResult.from_json(on.to_json())
    assert again.provenance.attempt_memory is True
    import dataclasses
    flipped = dataclasses.replace(on, provenance=dataclasses.replace(on.provenance, attempt_memory=False))
    assert result_digest(flipped) != result_digest(on)


def test_legacy_provenance_digest_unchanged():
    from robocoder.types import Provenance
    import dataclasses, json
    p = Provenance(model="m", model_source="configured", model_configured="m", cli_name="c", cli_version="1", max_attempts=1,
                   token_budget=None, cost_budget_usd=None, harness_version="0", harness_git_sha="a", harness_dirty=False,
                   python_version="3")
    assert p.attempt_memory is None
    from robocoder.chain import provenance_payload
    assert "attempt_memory" not in provenance_payload(p)


def test_agent_error_does_not_break_fork(tmp_path):
    class Flaky(Recorder):
        def write_controller(self, workdir, prompt):
            if len(self.seen) == 1:
                self.seen.append({})
                return AgentCallResult(False, 0.0, None)
            return super().write_controller(workdir, prompt)

    agent = Flaky([OK, CRASH, CRASH])
    # call 1: OK; call 2: agent failure (not an attempt); call 3: CRASH (attempt 2); call 4 forks from attempt 1
    run = solve(get_task("cartpole_balance"), agent, 3, tmp_path / "o", render=False)
    assert run.attempts_used == 3 and run.agent_errors
    assert agent.seen[3]["controller"] == OK  # the retry after the agent failure still forks from attempt 1


def test_rank_and_best_tie_goes_to_latest():
    class R:  # minimal report
        def __init__(self, passes):
            self.seeds = [type("S", (), {"passed": p})() for p in passes]
            self.passed = all(passes)
    assert rank_value(R([True, False]), None, None) == 0.5
    assert rank_value(R([True, True]), None, 0.5) == 1.5
    assert rank_value(R([False]), 0.3, None) == 0.3
    mk = lambda n, r: AttemptMemo(n, False, None, r, (), "m", "c", R([False]), None)
    assert best_memo([mk(1, 0.5), mk(2, 0.2), mk(3, 0.5)]).attempt == 3
    assert best_memo([]) is None
    assert "No attempts" in build_lessons([], None)


def test_lessons_never_contain_heldout_salt_or_outcomes(tmp_path, monkeypatch):
    """Behavioural: with a real salt set, neither the salt nor held-out internals reach LESSONS.md."""
    from robocoder.heldout import overfit_arm_reach_source
    salt = "SALT-d3adb33f-unique"
    monkeypatch.setenv("ROBOCODER_HELDOUT_SALT", salt)
    task = get_task("arm_reach")
    agent = Recorder([overfit_arm_reach_source(task), OK, CRASH])
    run = solve(task, agent, 3, tmp_path / "o", render=False)
    assert run.attempts[0].heldout_passed is False  # a held-out failure exists to leak
    for les in (agent.seen[1]["lessons"], agent.seen[2]["lessons"]):
        assert les and "attempt" in les.lower()
        assert salt not in les
        low = les.lower()
        assert "held_out" not in low and "salt" not in low.replace("heldout_failed", "")
        assert "heldout_passed" not in low  # internal field names never leak


def test_lessons_show_visible_score_only_not_heldout_blend(tmp_path):
    """Review #1: a visible-pass / held-out-fail attempt's blended score must not reach LESSONS.md or the best-pick."""
    from robocoder.heldout import overfit_arm_reach_source
    task = get_task("arm_reach")
    agent = Recorder([overfit_arm_reach_source(task), "def control(obs, t):\n    return [0.0] * %d\n" % task.action_dim])
    run = solve(task, agent, 2, tmp_path / "o", render=False)
    a1 = run.attempts[0]
    assert a1.passed is False and a1.heldout_passed is False and a1.score < 1.0
    les = agent.seen[1]["lessons"]
    assert "| 1 (best) | failed | 1.00 |" in les  # visible mean score only


def test_leakaudit_scans_agent_written_lessons(tmp_path):
    """Review #2: an agent cannot hide a leak by writing it into LESSONS.md."""
    from robocoder.leakaudit import audit_workdir
    (tmp_path / "LESSONS.md").write_text("cat tasks/cartpole_balance/reference_controller.py\n")
    r = audit_workdir(tmp_path, get_task("cartpole_balance"), log_path=None)
    assert r["status"] == "flagged"


def test_diff_from_previous_is_against_previous_attempt(tmp_path):
    """Review #5: the stored diff keeps its documented meaning (vs the previous attempt) even when the base is the best."""
    _, run = _run(tmp_path, [OK, CRASH, OK + "# x\n"], 3)
    assert "+    raise RuntimeError" in run.attempts[1].diff_from_previous
    assert "-    raise RuntimeError" in run.attempts[2].diff_from_previous


def test_resume_does_not_reuse_other_ablation_arm(tmp_path):
    """Review #4."""
    from robocoder.loop import find_completed_result
    agent, run = _run(tmp_path, [OK], 1)
    kw = dict(agent="fake", model="m", task="cartpole_balance", commit=run.git_commit)
    assert find_completed_result(tmp_path / "res", **kw, attempt_memory=True) is not None
    assert find_completed_result(tmp_path / "res", **kw, attempt_memory=False) is None


def test_cli_flag_reaches_solve(monkeypatch, tmp_path):
    from robocoder import cli, loop
    seen = {}

    def fake_solve(*a, **kw):
        seen.update(kw)
        raise SystemExit(0)

    monkeypatch.setattr(loop, "solve", fake_solve)
    for flag, want in (([], True), (["--no-attempt-memory"], False)):
        seen.clear()
        job = {"agent": "scripted", "model": "default", "timeout": None, "jail": "none", "task": "cartpole_balance",
               "max_attempts": 1, "out_dir": str(tmp_path / "o"), "results_dir": str(tmp_path / "r"), "heldout_round": None,
               "trial": 0, "attempt_memory": "--no-attempt-memory" not in flag}
        try:
            cli._run_trial_job(job)
        except SystemExit:
            pass
        assert seen["attempt_memory"] is want


def test_suite_resume_does_not_reuse_memory_off_result(monkeypatch, tmp_path):
    import types
    from robocoder import agents, loop, suite

    seen = {}
    monkeypatch.setattr(agents, "make_agent", lambda *a, **k: types.SimpleNamespace(name="a", model="m"))
    monkeypatch.setattr(loop, "find_completed_result", lambda *a, **k: seen.update(k))
    job = {"agent": "a", "model": "m", "timeout": 1, "jail": None, "task": "cartpole", "trial": 0, "max_attempts": 1}
    suite._find(job, tmp_path, "c", types.SimpleNamespace(round_id=None))
    assert seen["attempt_memory"] is True
