"""Roadmap 'Trustworthy score' item 2: multi-trial leaderboard columns, CLI trials/workers, Python/JS parity."""
from __future__ import annotations

import inspect
import json
import re
import subprocess
from dataclasses import asdict
from pathlib import Path

import pytest

from robocoder import cli
from robocoder.cli import main as cli_main
from robocoder.leaderboard import generate, load_results, tables, trials_table
from robocoder.types import AttemptRecord, RunResult

from tests.test_t7_mean_trials import _mk_run


def _group(agent: str, task: str, solved_flags: list[bool], *, model: str = "default") -> list[RunResult]:
    return [
        _mk_run(agent, task, ok, 1 if ok else 2, 10.0, f"{agent}-{task}-{i}", model=model)
        for i, ok in enumerate(solved_flags)
    ]


def test_trials_table_values_and_k() -> None:
    runs = [
        *_group("steady", "t1", [True] * 5),
        *_group("lucky", "t1", [True, False, False, True, True]),
        *_group("fresh", "t1", [True, True], model="v2"),  # fewer than k=5 trials
        *_group("lucky", "t2", [False] * 5),
        _mk_run("lucky", "t1", False, 0, 1.0, "inc", stopped_reason="agent_limit"),  # incomplete: ignored
    ]
    header, rows, k = trials_table(runs)
    assert k == 5
    assert header == ["agent", "task", "trials", "pass@1 (95% CI)", "pass^k"]
    by = {(r[0], r[1]): r for r in rows}
    assert by[("steady", "t1")][2:] == ["5", "100% [57%, 100%]", "100%"]
    # lucky t1: c=3 n=5; Wilson [23%, 88%]; pass^5 = 0
    assert by[("lucky", "t1")][2:] == ["5", "60% [23%, 88%]", "0%"]
    assert by[("lucky", "t2")][2:] == ["5", "0% [0%, 43%]", "0%"]
    assert by[("fresh (v2)", "t1")][2:] == ["2", "100% [34%, 100%]", "-"]
    assert [r[:2] for r in rows] == sorted(r[:2] for r in rows)


def test_trials_table_k_one_equals_pass_at_1() -> None:
    header, rows, k = trials_table([_mk_run("a", "t", True, 1, 1.0, "x")])
    assert k == 1
    assert rows == [["a", "t", "1", "100% [21%, 100%]", "100%"]]


def test_trials_table_empty() -> None:
    assert trials_table([]) == (["agent", "task", "trials", "pass@1 (95% CI)", "pass^k"], [], 0)


def test_existing_overall_and_matrix_unchanged_by_trials() -> None:
    runs = _group("lucky", "t1", [True, False, False, True, True])
    overall, matrix = tables(runs)
    assert overall[1][0][:2] + overall[1][0][4:5] == ["lucky", "3 / 5", "60%"]
    assert matrix[1][0][1] == "3/5 (60%, best 1 att, 10s)"


def test_markdown_has_trials_section(tmp_path: Path) -> None:
    from robocoder.leaderboard import render_markdown

    runs = _group("lucky", "t1", [True, False, False, True, True])
    md = render_markdown(*tables(runs), trials=trials_table(runs))
    assert "## Trials" in md
    assert "| lucky | t1 | 5 | 60% [23%, 88%] | 0% |" in md
    assert "k = 5" in md


def _run_web_trials(runs: list[RunResult]) -> dict:
    driver = r"""
const fs = require("fs");
const appSrc = fs.readFileSync(process.argv[1], "utf8");
const runs = JSON.parse(fs.readFileSync(0, "utf8"));
global.location = { search: "", href: "http://localhost/web/", origin: "http://localhost", hash: "" };
const mkEl = (tag) => ({
  tag, attrs: {}, children: [],
  setAttribute(k, v) { this.attrs[k] = v; },
  append(...kids) { this.children.push(...kids); },
  text() { return this.children.map((c) => typeof c === "string" ? c : c.text()).join(""); },
});
global.document = { getElementById: () => mkEl("div"), createElement: mkEl };
global.addEventListener = () => {};
const cut = appSrc.indexOf("function diffView(");
const fn = new Function("runs", appSrc.slice(0, cut) + "\nreturn leaderboard(runs);");
const nodes = fn(runs);
const t = nodes.find((n) => n.attrs && n.attrs.id === "trials");
const note = nodes.find((n) => n.attrs && n.attrs.id === "trials-note");
const rows = t.children[1].children.map((tr) => tr.children.map((td) => td.text()));
process.stdout.write(JSON.stringify({ rows, note: note ? note.text() : null }));
"""
    app_js = Path(__file__).resolve().parents[1] / "web" / "app.js"
    proc = subprocess.run(
        ["node", "-e", driver, str(app_js)], input=json.dumps([asdict(r) for r in runs]),
        capture_output=True, text=True, check=True,
    )
    return json.loads(proc.stdout)


def test_python_and_js_trials_parity_including_rounding_ties() -> None:
    runs = []
    # every (n, c) for n in 1..8 on its own task so Wilson/pass^k rounding is compared over many values
    for n in range(1, 9):
        for c in range(n + 1):
            runs += _group(f"a{n}", f"task_{c}", [True] * c + [False] * (n - c))
    runs += _group("lucky", "t1", [True, False, False, True, True])
    runs += _group("fresh", "t1", [True, True], model="v2")
    _, rows, k = trials_table(runs)
    web = _run_web_trials(runs)
    assert web["rows"] == rows
    assert str(k) in web["note"]


def test_leaderboard_md_written_with_trials(tmp_path: Path) -> None:
    results = tmp_path / "results"
    results.mkdir()
    for r in _group("lucky", "t1", [True, False, True]):
        (results / f"{r.run_id}.json").write_text(r.to_json())
    generate(results, tmp_path / "LEADERBOARD.md", tmp_path / "index.html")
    md = (tmp_path / "LEADERBOARD.md").read_text()
    assert "## Trials" in md and "67% [21%, 94%]" in md
    assert "pass^k" in (tmp_path / "index.html").read_text()


def test_js_pass_hat_k_no_negative_zero() -> None:
    app_js = Path(__file__).resolve().parents[1] / "web" / "app.js"
    driver = r"""
const fs = require("fs");
const appSrc = fs.readFileSync(process.argv[1], "utf8");
const cut = appSrc.indexOf("function trialsView(");
const fn = new Function(appSrc.slice(appSrc.indexOf("const WILSON_Z"), cut) + "\nreturn passHatK(5, 3, 5);");
const v = fn();
process.stdout.write(JSON.stringify({ value: v, isNegZero: Object.is(v, -0) }));
"""
    proc = subprocess.run(["node", "-e", driver, str(app_js)], capture_output=True, text=True, check=True)
    res = json.loads(proc.stdout)
    assert res["value"] == 0 and res["isNegZero"] is False


def test_cli_trials_runs_k_isolated_trials(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)
    cli_main(["run", "--agent", "scripted", "--task", "cartpole_balance", "--max-attempts", "1", "--trials", "5"])
    runs = load_results(tmp_path / "results")
    assert sorted(r.trial for r in runs) == [0, 1, 2, 3, 4]
    assert len({r.run_id for r in runs}) == 5
    assert len(list((tmp_path / "runs").glob("*_t[01234]"))) == 5


def test_cli_workers_matches_serial_and_resume_skips(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.chdir(tmp_path)
    args = ["run", "--agent", "scripted", "--task", "cartpole_balance", "--max-attempts", "1", "--trials", "4"]
    cli_main([*args, "--workers", "2"])
    runs = load_results(tmp_path / "results")
    assert sorted(r.trial for r in runs) == [0, 1, 2, 3]
    assert len({r.run_id for r in runs}) == 4
    capsys.readouterr()
    # --resume with workers: nothing left to run
    cli_main([*args, "--workers", "2", "--resume"])
    out = capsys.readouterr().out
    assert out.count("SKIPPED") == 4
    assert len(load_results(tmp_path / "results")) == 4


def test_cli_rejects_bad_workers(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit):
        cli_main(["run", "--agent", "scripted", "--task", "cartpole_balance", "--workers", "0"])
    assert "must be >= 1" in capsys.readouterr().err


def test_run_agents_matches_cli_on_fixed_seed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """W12a: the plain function grades, prints and returns exactly what `robocoder run` does."""
    for var in ("ROBOCODER_HELDOUT_SALT", "ROBOCODER_HELDOUT_ROUND"):
        monkeypatch.delenv(var, raising=False)

    def outcome(where: str, call) -> tuple:
        (tmp_path / where).mkdir()
        monkeypatch.chdir(tmp_path / where)
        code = call()
        # wall seconds are host timing, not a result
        out = re.sub(r"wall=\d+s", "wall=_", capsys.readouterr().out)
        runs = sorted(load_results(tmp_path / where / "results"), key=lambda r: r.trial)
        graded = [
            (r.agent, r.model, r.task, r.trial, r.solved, r.attempts_used, r.heldout_mode, r.score,
             [(a.passed, a.score, a.seeds, a.failure_reasons, a.controller_code) for a in r.attempts])
            for r in runs
        ]
        return code, out, graded

    via_cli = outcome("cli", lambda: cli_main(
        ["run", "--agent", "scripted", "--task", "cartpole_balance", "--max-attempts", "1", "--trials", "2"]))
    direct = outcome("direct", lambda: cli.run_agents("scripted", task="cartpole_balance", max_attempts=1, trials=2))
    assert direct == via_cli
    assert via_cli[0] == 1 and len(via_cli[2]) == 2 and "Summary: 0 solved, 2 unsolved" in via_cli[1]


def test_run_agents_signature_matches_cli_options(monkeypatch: pytest.MonkeyPatch) -> None:
    """Every `run` option reaches run_agents, and the function's defaults are the CLI's defaults."""
    seen: list[dict] = []
    signature = inspect.signature(cli.run_agents)

    def fake(*args, **kwargs) -> int:
        seen.append(dict(signature.bind(*args, **kwargs).arguments))
        return 7

    monkeypatch.setattr(cli, "run_agents", fake)
    assert cli_main(["run", "--agent", "scripted", "--task", "arm_reach"]) == 7
    defaults = {n: p.default for n, p in signature.parameters.items() if p.default is not inspect.Parameter.empty}
    assert seen[0] == {**defaults, "agent": "scripted", "task": "arm_reach"}

    cli_main(["run", "--agent", "scripted", "--spec", "s.json", "--max-attempts", "2", "--model", "m", "--timeout", "3",
              "--no-attempt-memory", "--jail", "none", "--egress", "off", "--heldout-round", "r9", "--trials", "4",
              "--workers", "5", "--resume"])
    assert seen[1] == {
        "agent": "scripted", "task": None, "spec": "s.json", "max_attempts": 2, "model": "m", "timeout": 3.0,
        "attempt_memory": False, "jail": "none", "egress": "off", "heldout_round": "r9", "trials": 4, "workers": 5,
        "resume": True,
    }


@pytest.mark.parametrize("kwargs", [{}, {"task": "arm_reach", "spec": "s.json"}])
def test_run_agents_needs_exactly_one_of_task_and_spec(kwargs: dict) -> None:
    with pytest.raises(ValueError, match="exactly one of task and spec"):
        cli.run_agents("scripted", **kwargs)
