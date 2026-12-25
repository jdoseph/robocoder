from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import time
from dataclasses import asdict
from pathlib import Path

import pytest

from robocoder.agents.base import run_cli
from robocoder.episode import evaluate, report_markdown
from robocoder.leaderboard import fmt_duration, generate, label, load_results, tables
from robocoder.sandbox import ControllerProcess
from robocoder.tasks import get_task
from robocoder.types import AttemptRecord, EpisodeReport, RunResult, SeedResult


def _run(
    agent: str,
    task: str,
    solved: bool,
    attempts_used: int,
    wall: float,
    run_id: str,
    model: str = "default",
    attempts: list[AttemptRecord] | None = None,
    heldout_pass_rate: float | None = None,
) -> RunResult:
    if attempts is None:
        attempts = [AttemptRecord(i + 1, solved and i + 1 == attempts_used, [], 1.0, 1.0) for i in range(attempts_used)]
    return RunResult(
        agent=agent,
        model=model,
        task=task,
        solved=solved,
        attempts_used=attempts_used,
        attempts=attempts,
        total_wall_seconds=wall,
        started_at="2026-01-01T00:00:00+00:00",
        harness_version="0.1.0",
        git_commit=None,
        run_id=run_id,
        heldout_passed=None if heldout_pass_rate is None else heldout_pass_rate == 1.0,
        heldout_pass_rate=heldout_pass_rate,
    )


def test_leaderboard_metrics_and_parity_with_web() -> None:
    runs = [
        _run(
            "alpha", "t1", False, 3, 9.0, "r1", model="",
            attempts=[AttemptRecord(1, False, ["timeout"], 1.0, 1.0, input_tokens=None, output_tokens=50, cost_usd=0.025)],
            heldout_pass_rate=0.0,
        ),
        _run(
            "alpha", "t1", True, 1, 2.5, "r2", model="",
            attempts=[AttemptRecord(1, True, [], 1.0, 1.0, input_tokens=100, output_tokens=20, cost_usd=0.10)],
            heldout_pass_rate=0.25,
        ),
        _run(
            "alpha", "t1", True, 2, 1.0, "r3", model="",
            attempts=[AttemptRecord(1, True, [], 1.0, 1.0)],
            heldout_pass_rate=1.0,
        ),
        _run("alpha", "t2", False, 2, 2.5, "r4", model="", heldout_pass_rate=0.0),
        *[_run("alpha", f"t{i}", False, 2, 2.5, f"r{i + 3}", model="") for i in range(3, 9)],
        _run("beta", "t1", True, 1, 60.5, "b1", heldout_pass_rate=1.0),
        _run("beta", "t2", True, 1, 60.5, "b2", heldout_pass_rate=1.0),
        _run("beta", "t3", True, 1, 60.5, "b3", heldout_pass_rate=1.0),
        _run("beta", "t4", True, 2, 60.5, "b4", heldout_pass_rate=1.0),
    ]

    assert label(runs[0]) == "alpha"
    assert fmt_duration(2.5) == "3s"
    assert fmt_duration(60.5) == "1m01s"

    overall, matrix = tables(runs)
    by_agent = {row[0]: row for row in overall[1]}
    assert by_agent["beta"] == ["beta", "4 / 4", "0", "0", "100%", "1.3", "1m01s", "-", "-", "unknown", "unknown", "100%", "-", "-"]
    assert by_agent["alpha"] == ["alpha", "2 / 10", "0", "0", "8%", "1.5", "3s", "170", "$0.13", "unknown", "unknown", "21%", "-", "-"]

    matrix_by_agent = {row[0]: row for row in matrix[1]}
    t1_idx = matrix[0].index("t1")
    assert matrix_by_agent["alpha"][t1_idx] == "2/3 (67%, best 1 att, 3s)"
    assert matrix_by_agent["beta"][t1_idx] == "✓ 1 att, 1m01s"

    driver = r"""
const fs = require("fs");
const appSrc = fs.readFileSync(process.argv[1], "utf8");
const runs = JSON.parse(fs.readFileSync(0, "utf8"));
global.location = { search: "", href: "http://localhost/web/", origin: "http://localhost", hash: "" };
const mkEl = (tag) => {
  const node = {
    tag, attrs: {}, children: [],
    setAttribute(k, v) { this.attrs[k] = v; },
    append(...kids) { this.children.push(...kids); },
    text() { return this.children.map((c) => typeof c === "string" ? c : c.text()).join(""); },
  };
  return node;
};
global.document = {
  getElementById: () => mkEl("div"),
  createElement: mkEl,
};
global.addEventListener = () => {};
const cut = appSrc.indexOf("function diffView(");
const fn = new Function("runs", appSrc.slice(0, cut) + "\nreturn leaderboard(runs);");
const tabs = fn(runs).filter((n) => n.tag === "table");
const t1 = tabs.find((n) => n.attrs.id === "leaderboard"), t2 = tabs.find((n) => n.attrs.id === "matrix");
const extractRows = (tbl) => tbl.children[1].children.map((tr) => tr.children.map((td) => td.text()));
process.stdout.write(JSON.stringify({ overall: extractRows(t1), matrix: extractRows(t2) }));
"""
    proc = subprocess.run(
        ["node", "-e", driver, str(Path(__file__).resolve().parents[1] / "web" / "app.js")],
        input=json.dumps([asdict(r) for r in runs]),
        capture_output=True,
        text=True,
        check=True,
    )
    web = json.loads(proc.stdout)
    assert overall[1] == web["overall"]
    assert matrix[1] == web["matrix"]


def _pid_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    try:  # the process can exit after kill(0)
        fields = Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()
    except (FileNotFoundError, ProcessLookupError):  # gone before the open, or between the open and the read
        return False
    return not (fields and fields[0] == "Z")


def _wait_gone(pid: int, timeout: float = 2.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if not _pid_alive(pid):
            return True
        time.sleep(0.05)
    return not _pid_alive(pid)


def _descendant_pids(root_pid: int) -> set[int]:
    children: dict[int, list[int]] = {}
    for entry in Path("/proc").iterdir():
        if not entry.name.isdigit():
            continue
        try:
            fields = (entry / "stat").read_text().rsplit(")", 1)[1].split()
            ppid = int(fields[1])
            children.setdefault(ppid, []).append(int(entry.name))
        except (OSError, IndexError, ValueError):
            continue
    seen: set[int] = set()
    stack = list(children.get(root_pid, ()))
    while stack:
        pid = stack.pop()
        if pid not in seen:
            seen.add(pid)
            stack.extend(children.get(pid, ()))
    return seen


def test_pid_alive_when_process_exits_between_open_and_read(monkeypatch: pytest.MonkeyPatch) -> None:
    child = subprocess.Popen(["sleep", "60"])
    raced = False

    def read_text(path: Path) -> str:
        nonlocal raced
        assert path == Path(f"/proc/{child.pid}/stat")
        with open(path) as f:
            child.kill()
            child.wait()
            raced = True
            return f.read()  # the kernel raises ESRCH here

    try:
        monkeypatch.setattr(Path, "read_text", read_text)
        assert _pid_alive(child.pid) is False  # issue #131
        assert raced
    finally:
        child.kill()
        child.wait()


def test_controller_process_kills_grandchild_on_exit(tmp_path: Path) -> None:
    controller = tmp_path / "controller.py"
    controller.write_text(
        "import ctypes, os, time\n"
        "libc = ctypes.CDLL(None)\n"
        "def control(obs, t):\n"
        "    pid = libc.fork()\n"
        "    if pid == 0:\n"
        "        time.sleep(60)\n"
        "        os._exit(0)\n"
        "    return [float(pid)]\n"
    )
    grandchild_pids: set[int] = set()
    try:
        with ControllerProcess(controller, 1, wall_limit=15.0) as proc:
            proc.reset(0)
            before = _descendant_pids(proc._proc.pid)
            [raw_pid] = proc.step({}, 0.0)
            assert int(raw_pid) > 0
            grandchild_pids = _descendant_pids(proc._proc.pid) - before
            assert grandchild_pids, "expected a forked grandchild process"
            assert all(_pid_alive(p) for p in grandchild_pids)
        for pid in grandchild_pids:
            assert _wait_gone(pid), f"grandchild {pid} survived ControllerProcess.__exit__"
    finally:
        for pid in grandchild_pids:
            if _pid_alive(pid):
                try:
                    os.kill(pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass


def test_run_cli_timeout_kills_grandchild(tmp_path: Path) -> None:
    import fcntl

    lock_path = tmp_path / "grandchild.lock"
    grandchild = (
        f"import fcntl, time\n"
        f"f = open({str(lock_path)!r}, 'w')\n"
        f"fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)\n"
        f"print('locked', flush=True)\n"
        f"time.sleep(60)\n"
    )
    script = (
        f"import subprocess, sys, time\n"
        f"subprocess.Popen([sys.executable, '-c', {grandchild!r}])\n"
        f"time.sleep(60)\n"
    )
    ok, _, out = run_cli([sys.executable, "-c", script], tmp_path, timeout=0.6)
    assert not ok
    assert "locked" in out
    deadline = time.monotonic() + 2.0
    released = False
    with open(lock_path, "a+") as f:
        while time.monotonic() < deadline:
            try:
                fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
                released = True
                break
            except BlockingIOError:
                time.sleep(0.05)
    assert released, "grandchild survived run_cli timeout and still holds lock"


def test_leaderboard_generate_handles_missing_dirs(tmp_path: Path) -> None:
    results_dir = tmp_path / "missing" / "results"
    md_path = tmp_path / "nested" / "md" / "LEADERBOARD.md"
    html_path = tmp_path / "nested" / "html" / "index.html"

    assert load_results(results_dir) == []
    runs = generate(results_dir, md_path, html_path)
    assert runs == []
    assert md_path.exists()
    assert "# Leaderboard" in md_path.read_text()
    assert html_path.exists()
    assert json.loads((results_dir / "index.json").read_text()) == []


def _parse_strict_json(text: str) -> object:
    def reject_constant(token: str) -> object:
        raise ValueError(f"non-standard JSON constant: {token}")

    return json.loads(text, parse_constant=reject_constant)


def test_evaluate_rejects_empty_seeds(tmp_path: Path) -> None:
    task = get_task("cartpole_balance")
    controller = tmp_path / "controller.py"
    controller.write_text("def control(obs, t):\n    return [0.0]\n")
    with pytest.raises(ValueError, match="seed"):
        evaluate(task, controller, [], tmp_path / "out", render=False)


def test_reports_serialize_non_finite_floats_as_strict_json(tmp_path: Path) -> None:
    report = EpisodeReport(
        task="cartpole_balance",
        controller_sha256="ab" * 32,
        passed=False,
        seeds=[
            SeedResult(
                seed=0,
                passed=False,
                failure_reason="pole_fell",
                message="diverged",
                metrics={"nan_m": float("nan"), "inf_m": float("inf"), "ninf_m": float("-inf"), "ok": 1.5},
                sim_time=float("nan"),
                steps=1,
            ),
        ],
        wall_seconds=float("inf"),
        isolation="audit_hook",
    )
    raw = report.to_json()
    parsed = _parse_strict_json(raw)
    assert parsed["wall_seconds"] is None
    assert parsed["seeds"][0]["sim_time"] is None
    assert parsed["seeds"][0]["metrics"] == {"nan_m": None, "inf_m": None, "ninf_m": None, "ok": 1.5}

    reloaded = EpisodeReport.from_json(raw)
    md = report_markdown(reloaded)
    assert "ok=1.5" in md and "nan_m=-" in md

    run = _run(
        "claude", "cartpole_balance", False, 1, float("inf"), "nan1",
        attempts=[
            AttemptRecord(
                1, False, ["timeout"], float("nan"), float("-inf"),
                cost_usd=float("nan"), heldout_pass_rate=float("inf"),
            ),
        ],
        heldout_pass_rate=float("nan"),
    )
    run_raw = run.to_json()
    run_parsed = _parse_strict_json(run_raw)
    assert run_parsed["total_wall_seconds"] is None
    assert run_parsed["heldout_pass_rate"] is None
    assert run_parsed["attempts"][0]["agent_seconds"] is None
    assert run_parsed["attempts"][0]["eval_seconds"] is None
    assert run_parsed["attempts"][0]["cost_usd"] is None
    assert run_parsed["attempts"][0]["heldout_pass_rate"] is None

    results_dir = tmp_path / "results"
    results_dir.mkdir()
    (results_dir / "run.json").write_text(run_raw)
    generate(results_dir, tmp_path / "L.md", tmp_path / "i.html")
    index_parsed = _parse_strict_json((results_dir / "index.json").read_text())
    assert index_parsed[0]["total_wall_seconds"] is None



