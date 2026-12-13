import json
from pathlib import Path

import pytest

from robocoder.leaderboard import generate, load_results
from robocoder.types import AttemptRecord, RunResult


def make_run(agent: str, task: str, solved: bool, n: int, wall: float, run_id: str, model: str = "default", cost: float | None = None) -> RunResult:
    attempts = [
        AttemptRecord(i + 1, solved and i + 1 == n, [], 1.0, 1.0, input_tokens=100 if cost else None, output_tokens=10 if cost else None, cost_usd=cost)
        for i in range(n)
    ]
    return RunResult(agent, model, task, solved, n, attempts, wall, "2026-01-01T00:00:00+00:00", "0.1.0", None, run_id)


def write(results: Path, runs: list[RunResult]) -> None:
    results.mkdir()
    for r in runs:
        (results / f"{r.agent}_{r.task}_{r.run_id}.json").write_text(r.to_json())


def test_leaderboard_tables_and_index(tmp_path: Path) -> None:
    results = tmp_path / "results"
    write(results, [
        make_run("claude", "cartpole_balance", True, 2, 190, "a1", "opus", 0.5),
        make_run("claude", "arm_reach", False, 4, 300, "a2", "opus", 0.25),
        make_run("scripted", "cartpole_balance", False, 2, 3, "b1"),
        make_run("scripted", "arm_reach", False, 2, 4, "b2"),
    ])
    md, page = tmp_path / "LEADERBOARD.md", tmp_path / "docs" / "index.html"
    generate(results, md, page)
    text = md.read_text()

    assert "| claude (opus) | 1 / 2 | 0 | 0 | 50% | 2.0 | 4m05s | 660 | $2.00 |" in text
    assert "| scripted | 0 / 2 | 0 | 0 | 0% | - | 4s | - | - |" in text
    assert text.index("claude (opus) |") < text.index("| scripted |")
    assert "| claude (opus) | ✗ 4 att | ✓ 2 att, 3m10s |" in text
    assert "| scripted | ✗ 2 att | ✗ 2 att |" in text
    assert "<td>✓ 2 att, 3m10s</td>" in page.read_text()

    index = json.loads((results / "index.json").read_text())
    assert len(index) == 4 and {r["run_id"] for r in index} == {"a1", "a2", "b1", "b2"}
    assert len(load_results(results)) == 4


def test_generate_is_deterministic_and_ignores_index(tmp_path: Path) -> None:
    results = tmp_path / "results"
    write(results, [make_run("claude", "arm_reach", True, 1, 45, "a1")])
    md, page = tmp_path / "L.md", tmp_path / "i.html"
    generate(results, md, page)
    first = (md.read_text(), page.read_text())
    generate(results, md, page)
    assert (md.read_text(), page.read_text()) == first
    assert "✓ 1 att, 45s" in first[0]


def test_load_results_skips_corrupt_and_foreign_json_with_warning(tmp_path: Path) -> None:
    results = tmp_path / "results"
    write(results, [make_run("claude", "cartpole_balance", True, 1, 30, "good1", "sonnet")])
    (results / "zz_corrupt.json").write_text("{bad")
    (results / "foreign_obj.json").write_text(json.dumps({"hello": "world"}))
    (results / "foreign_list.json").write_text(json.dumps([1, 2, 3]))
    (results / "bad_attempts.json").write_text(json.dumps({
        "agent": "x", "model": "m", "task": "t", "solved": True, "attempts_used": 1,
        "attempts": "not-a-list", "total_wall_seconds": 1.0, "started_at": "2026-01-01T00:00:00Z",
        "harness_version": "0.1.0", "git_commit": None,
    }))
    (results / "bad_encoding.json").write_bytes(b"\xff\xfe\x00")
    (results / "subdir.json").mkdir()

    md, page = tmp_path / "LEADERBOARD.md", tmp_path / "docs" / "index.html"
    with pytest.warns(UserWarning) as record:
        runs = generate(results, md, page)

    assert [r.run_id for r in runs] == ["good1"]
    assert "| claude (sonnet) | 1 / 1 | 0 | 0 | 100% |" in md.read_text()
    assert "claude (sonnet)" in page.read_text()
    index = json.loads((results / "index.json").read_text())
    assert [r["run_id"] for r in index] == ["good1"]

    messages = "\n".join(str(w.message) for w in record)
    for bad_name in ("zz_corrupt.json", "foreign_obj.json", "foreign_list.json", "bad_attempts.json", "bad_encoding.json", "subdir.json"):
        assert bad_name in messages


def test_load_results_dedupes_by_run_id_first_wins(tmp_path: Path) -> None:
    results = tmp_path / "results"
    write(results, [make_run("claude", "arm_reach", True, 1, 10, "same")])
    (results / "claude_arm_reach_zz_copy.json").write_text(make_run("claude", "arm_reach", False, 3, 99, "same").to_json())
    with pytest.warns(UserWarning, match="duplicate run"):
        runs = load_results(results)
    assert len(runs) == 1 and runs[0].solved and runs[0].attempts_used == 1
