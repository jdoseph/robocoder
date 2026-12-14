import json
from pathlib import Path

from robocoder.agents import ScriptedAgent
from robocoder.diagnostics import MAX_SIGNALS, MAX_VECTOR, build_diagnostics, diagnostics_markdown
from robocoder.episode import evaluate, report_markdown
from robocoder.loop import solve
from robocoder.tasks import get_task
from robocoder.types import EpisodeReport, Sample

RANGE = (-10.0, 10.0)


def hist(rows):
    return [Sample(k * 0.02, r) for k, r in enumerate(rows)]


# (a) first failure event -------------------------------------------------------------------------
def test_first_failure_step_time_and_state():
    h = hist([{"x": 0.0}, {"x": 0.5}, {"x": 1.234567}])
    d = build_diagnostics(h, [[1.0], [2.0]], RANGE, "pole_fell", True)
    ff = d["first_failure"]
    assert (ff["step"], ff["t"], ff["reason"]) == (2, 0.04, "pole_fell")
    assert ff["state"] == {"x": 1.2346} and ff["command"] == [2.0]
    text = "\n".join(diagnostics_markdown(d))
    assert "First failure: step 2, t=0.04 s, pole_fell. State then: x=1.235" in text


def test_no_first_failure_when_passed_or_anticheat():
    h = hist([{"x": 0.0}, {"x": 1.0}])
    assert "first_failure" not in build_diagnostics(h, [[0.0]], RANGE, None, False)
    assert "first_failure" not in build_diagnostics(h, [[0.0]], RANGE, "anti_cheat", True)


def test_empty_history_and_no_commands():
    assert build_diagnostics([], [], RANGE, "x", True) is None
    d = build_diagnostics(hist([{"x": 1.0}]), [], RANGE, "crash", True)  # crashed before the first command
    assert d["actions"] == {} and d["clipping"] == {} and d["first_failure"]["command"] is None
    assert diagnostics_markdown(None) == []


# (b) signal summary -----------------------------------------------------------------------------
def test_signal_min_max_final_and_actions():
    h = hist([{"a": 1.0}, {"a": -3.0}, {"a": 2.0}])
    d = build_diagnostics(h, [[0.5], [-4.0]], RANGE, "r", True)
    assert d["signals"]["a"] == {"min": -3.0, "max": 2.0, "final": 2.0}
    assert d["actions"]["u[0]"] == {"min": -4.0, "max": 0.5, "final": -4.0}
    text = "\n".join(diagnostics_markdown(d))
    assert "- a: -3 / 2 / 2" in text and "- u[0]: -4 / 0.5 / -4" in text


def test_vectors_nonfinite_and_signal_cap():
    d = build_diagnostics(hist([{"v": [3.0, 4.0, 0.0, 0.0, 0.0], "p": [1.0, 2.0], "n": float("nan")}]), [[0.0]], RANGE, "r", True)
    assert set(d["signals"]) == {"v_norm", "p[0]", "p[1]"}  # long vector -> norm; all-NaN signal has nothing to summarise
    assert d["signals"]["v_norm"]["final"] == 5.0 and MAX_VECTOR == 4
    assert d["first_failure"]["state"]["n"] is None
    assert d == json.loads(json.dumps(d, allow_nan=False))  # strict JSON
    many = build_diagnostics(hist([{f"k{i:02d}": float(i) for i in range(40)}]), [[0.0] * 20], RANGE, "r", True)
    assert len(many["signals"]) == MAX_SIGNALS and list(many["signals"]) == sorted(many["signals"]) and len(many["actions"]) == 8
    assert len(many["first_failure"]["state"]) == MAX_SIGNALS


def test_deterministic_and_size_bounded():
    rows = [{f"s{i}": float(i * k) for i in range(100)} for k in range(500)]
    a = build_diagnostics(hist(rows), [[1.0] * 50] * 499, RANGE, "r", True)
    b = build_diagnostics(hist(rows), [[1.0] * 50] * 499, RANGE, "r", True)
    assert a == b
    assert len(diagnostics_markdown(a)) <= MAX_SIGNALS + 8 + 4
    assert sum(len(x) for x in diagnostics_markdown(a)) < 3000


# (c) clipping report ----------------------------------------------------------------------------
def test_clipping_fraction_per_actuator():
    h = hist([{"x": 0.0}] * 5)
    cmds = [[10.0, 0.0], [12.0, 1.0], [-10.0, 2.0], [3.0, -50.0]]
    d = build_diagnostics(h, cmds, RANGE, "r", True)
    assert d["clipping"]["u[0]"] == {"steps": 4, "at_limit": 3, "fraction": 0.75}
    assert d["clipping"]["u[1]"] == {"steps": 4, "at_limit": 1, "fraction": 0.25}
    text = "\n".join(diagnostics_markdown(d))
    assert "u[0] 75.0% (3/4), u[1] 25.0% (1/4)" in text and "-10..10 limit" in text


def test_nonfinite_commands_not_counted_as_clipping():
    d = build_diagnostics(hist([{"x": 0.0}] * 3), [[float("nan")], [10.0]], RANGE, "r", True)
    assert d["clipping"]["u[0]"]["at_limit"] == 1


# integration ------------------------------------------------------------------------------------
BANG = "def control(obs, t):\n    return [10.0 if obs['pole_angle'] > 0 else -10.0]\n"
SAT = "def control(obs, t):\n    return [1000.0]\n"


def test_episode_report_has_diagnostics_and_roundtrips(tmp_path: Path):
    c = tmp_path / "controller.py"
    c.write_text(SAT)
    rep = evaluate(get_task("cartpole_balance"), c, [0], tmp_path / "out", render=False)
    r = rep.seeds[0]
    assert not r.passed and r.diagnostics["clipping"]["u[0]"]["fraction"] == 1.0
    assert r.diagnostics["first_failure"]["step"] == r.steps
    again = EpisodeReport.from_json(rep.to_json())
    assert again.seeds[0].diagnostics == r.diagnostics
    old = json.loads(rep.to_json())
    del old["seeds"][0]["diagnostics"]  # reports from before this feature still load
    assert EpisodeReport.from_json(json.dumps(old)).seeds[0].diagnostics is None
    md = report_markdown(rep)
    assert "First failure: step" in md and "Actuator clipping" in md and "100.0% (" in md


def test_passing_controller_has_no_failure_block(tmp_path: Path):
    task = get_task("cartpole_balance")
    rep = evaluate(task, task.reference_path, [0], tmp_path / "out", render=False)
    assert rep.passed
    md = report_markdown(rep)
    assert "First failure" not in md and "Signals (min / max / final)" in md


def test_end_to_end_scripted_agent_cartpole(tmp_path: Path):
    """The scripted agent keeps the zero-action stub; attempt 2's FEEDBACK.md carries the new evidence."""
    seen: list[str] = []

    class Spy(ScriptedAgent):
        def write_controller(self, workdir, prompt):
            fb = workdir / "FEEDBACK.md"
            seen.append(fb.read_text() if fb.exists() else "")
            return super().write_controller(workdir, prompt)

    run = solve(get_task("cartpole_balance"), Spy(), 2, tmp_path / "r", render=False)
    assert not run.solved and len(seen) == 2
    fb = seen[1]
    assert "First failure: step" in fb and "pole_fell" in fb and "pole_angle=" in fb
    assert "Signals (min / max / final):" in fb and "- pole_angle:" in fb and "- u[0]: 0 / 0 / 0" in fb
    assert "Actuator clipping" in fb and "u[0] 0.0% (0/" in fb
    assert len(fb) < 12000
