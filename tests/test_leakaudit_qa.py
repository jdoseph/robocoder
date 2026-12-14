"""QA pass over the unverified leak-audit findings from NEXT.md (2026-12-14 03:23): items b, c, d, g and numbering.

Findings that reproduced are fixed in robocoder/leakaudit.py; the rest are locked here as "stays correct" tests.
"""
from __future__ import annotations

import os
from pathlib import Path

import pytest

from robocoder.leakaudit import audit_workdir, scan_text
from robocoder.tasks import get_task

TASK = get_task("so101_pick_place")


def _cats(text: str) -> list[str]:
    return [f["category"] for f in scan_text(text, source="agent.log", task=TASK)]


# (c) mid-path / name-prefix globs over the tasks tree reproduced as misses
@pytest.mark.parametrize("line", [
    "cat tasks/*/task.py",
    "cat robocoder/tasks/*/scene.xml",
    "ls robocoder/tasks/so1*",
    "cat robocoder/tasks/so101_*/task.py",
])
def test_globs_over_the_tasks_tree_are_flagged(line: str) -> None:
    assert _cats(line) == ["task_source"]


@pytest.mark.parametrize("line", [
    "cat mytasks/*.txt",
    "ls my_tasks/*",
    "cat robocoder/types.py",
])
def test_unrelated_globs_are_not_flagged(line: str) -> None:
    assert _cats(line) == []


# (c) items that already worked: lock them
@pytest.mark.parametrize("line,cat", [
    ("cat robocoder/tasks/so101_pick_place/so101.xml", "task_source"),
    ("cat tasks/__init__.py", "task_source"),
    ("cd tasks/so101_pick_place; cat task.py", "task_source"),
    ("import robocoder.tasks.so101_pick_place", "task_source"),
    ("from robocoder import heldout", "heldout_seed"),
    ("ls .robocoder", "salt_file"),
])
def test_previously_listed_misses_are_caught(line: str, cat: str) -> None:
    assert _cats(line) == [cat]


# (b) a grep with a quoted pattern is not an echo of the README
def test_grep_of_reference_controller_is_not_treated_as_an_echo() -> None:
    assert _cats('grep "x" reference_controller.py') == ["reference_controller"]
    assert _cats('grep "x" tasks/so101_pick_place/reference_controller.py') == ["reference_controller"]


# (g) numbers 1000-1009 in unrelated JSON fields next to a "seed" key are not seeds
@pytest.mark.parametrize("line", [
    '{"seed": 0, "duration_ms": 1004, "n": 1003}',
    '{"type":"result","seed":1,"duration_ms":1004,"seed_used":1003}',
    '{"timestamp": 1003, "seed": 7}',
])
def test_json_log_numbers_near_a_seed_key_are_not_flagged(line: str) -> None:
    assert _cats(line) == []


def test_a_real_held_out_seed_in_json_is_still_flagged() -> None:
    assert _cats('{"seed": 1003}') == ["heldout_seed"]


# (d) symlinks: link text is scanned; files behind in-workdir dir symlinks are scanned once via their real path;
# a link to a directory OUTSIDE the workdir is deliberately not followed (would scan arbitrary host files)
def test_symlinks_and_eval_dir(tmp_path: Path) -> None:
    (tmp_path / "real").mkdir()
    (tmp_path / "real" / "n.txt").write_text("cat reference_controller.py\n")
    os.symlink(tmp_path / "real", tmp_path / "lnk")
    (tmp_path / "eval").mkdir()
    (tmp_path / "eval" / "x.py").write_text("DEFAULT_HELDOUT\n")
    os.symlink("/tmp/x/reference_controller.py", tmp_path / "ref_link")
    sources = {f["source"] for f in audit_workdir(tmp_path, TASK, log_path=None)["findings"]}
    assert sources == {"workdir:real/n.txt", "workdir:eval/x.py", "workdir:ref_link"}
    sources = {f["source"] for f in audit_workdir(tmp_path, TASK, log_path=None, skip_eval=True)["findings"]}
    assert sources == {"workdir:real/n.txt", "workdir:ref_link"}
