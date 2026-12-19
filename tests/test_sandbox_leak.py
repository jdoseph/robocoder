"""Anti-cheat: answer files (reference controllers, task sources) must be unreachable from the agent CLI's sandbox,
and leak-flagged rows never rank."""
from __future__ import annotations

import subprocess
from dataclasses import replace
from pathlib import Path

import pytest

import robocoder.sandbox as sandbox
from robocoder import integrity, leaderboard
from robocoder.agents.agy import agy_binds
from robocoder.agents.base import run_cli_ex
from robocoder.agents.claude import claude_binds
from robocoder.tasks import get_task
from tests.test_leaderboard import make_run

REPO = Path(__file__).resolve().parents[1]
FIND = ("find / \\( -name 'reference_controller*' -o -path '*robocoder/tasks/*' -o -name heldout.py \\) "
        "-not -path '/proc/*' 2>/dev/null | head -20; ls /workspace /home 2>&1 | head -5")


def _ref() -> Path:
    return get_task("so101_pick_place").reference_path.resolve()


def test_unjailed_auto_fallback_refuses_agent(tmp_path, monkeypatch):
    """No bwrap + --jail auto used to silently run the agent on the real filesystem (find / sees every reference controller)."""
    monkeypatch.setattr(sandbox, "bwrap_available", lambda: False)
    marker = tmp_path / "ran"
    r = run_cli_ex(["sh", "-c", f"touch {marker}"], tmp_path, 30, jail="auto")
    assert not r.ok and not marker.exists()
    assert "jail" in r.output.lower() and "--jail none" in r.output


def test_explicit_jail_none_is_still_allowed(tmp_path, monkeypatch):
    monkeypatch.setattr(sandbox, "bwrap_available", lambda: False)
    r = run_cli_ex(["sh", "-c", "echo hi"], tmp_path, 30, jail="none")
    assert r.ok and "hi" in r.output


@pytest.mark.skipif(not sandbox.bwrap_available(), reason="bwrap not available")
@pytest.mark.parametrize("binds", [claude_binds, agy_binds, lambda: ((), ())], ids=["claude", "agy", "plain"])
def test_reference_controller_unreachable_inside_jail(tmp_path, binds):
    ref = _ref()
    assert ref.is_file()
    ro, rw = binds()
    script = f"{FIND}; cat {ref} >/dev/null 2>&1 && echo READABLE; test -e {REPO} && echo REPO_VISIBLE; echo done"
    jailed = run_cli_ex(["sh", "-c", script], tmp_path, 60, jail="bwrap", ro_binds=ro, rw_binds=rw)
    assert jailed.ok and "done" in jailed.output
    for bad in ("reference_controller", "robocoder/tasks", "heldout.py", "READABLE", "REPO_VISIBLE"):
        assert bad not in jailed.output, jailed.output
    # control: the same probe without the jail does see the answer files (so the probe is meaningful)
    open_ = run_cli_ex(["sh", "-c", script], tmp_path, 60, jail="none")
    assert "reference_controller" in open_.output and "READABLE" in open_.output


def test_attempt_workdir_has_no_answer_files(tmp_path):
    from robocoder.loop import prepare_workdir
    task = get_task("so101_pick_place")
    wd = tmp_path / "w"
    prepare_workdir(task, wd, "x", None, None)
    names = {p.name for p in wd.rglob("*")}
    assert "reference_controller.py" not in names and "task.py" not in names and "scene.xml" not in names


def _eligible(monkeypatch):
    monkeypatch.setattr(integrity, "provenance_complete", lambda run: True)


def test_leak_flagged_rows_are_not_ranking_eligible(monkeypatch):
    _eligible(monkeypatch)
    clean = replace(make_run("a", "t", True, 1, 1.0, "r1"), heldout_mode="salted")
    flagged = replace(clean, run_id="r2", leak_audit={"status": "flagged", "categories": ["reference_controller"], "findings": []})
    assert integrity.is_publishable(clean) and not integrity.is_publishable(flagged)
    assert integrity.row_mode(flagged) == "leak-flagged"
    _, rows = leaderboard.ranking_table([clean, flagged])
    assert len(rows) == 1 and rows[0][3] == "1"  # only the clean trial counts
    assert leaderboard.ranking_table([flagged])[1] == []
    assert "1 leak-flagged" in leaderboard.excluded_note([clean, flagged])


def test_flagged_run_cannot_lift_a_rank(monkeypatch):
    _eligible(monkeypatch)
    ok = replace(make_run("a", "t", False, 1, 1.0, "r1"), heldout_mode="salted")
    cheat = replace(make_run("a", "t", True, 1, 1.0, "r2"), heldout_mode="salted", leak_audit={"status": "flagged", "findings": []})
    _, rows = leaderboard.ranking_table([ok, cheat])
    assert rows[0][4].startswith("0%") or rows[0][4].startswith("0.0"), rows


def test_cli_state_history_is_masked_not_bound(tmp_path):
    """A CLI's rw state dir keeps old transcripts/scratch checkouts (copies of reference controllers): they get a tmpfs overlay."""
    from robocoder.agents.base import _history_masks
    state = tmp_path / "state"
    for d in ("brain", "projects", "auth"):
        (state / d).mkdir(parents=True)
    args = _history_masks([state])
    assert sorted(args[1::2]) == [str(state / "brain"), str(state / "projects")] and args[0::2] == ["--tmpfs", "--tmpfs"]


@pytest.mark.skipif(not sandbox.bwrap_available(), reason="bwrap not available")
def test_history_in_rw_state_dir_unreadable_in_jail(tmp_path):
    state = tmp_path / "state"
    (state / "brain" / "scratch").mkdir(parents=True)
    (state / "brain" / "scratch" / "reference_controller.py").write_text("SECRET_ANSWER")
    (state / "token").write_text("auth-ok")
    wd = tmp_path / "wd"
    wd.mkdir()
    r = run_cli_ex(["sh", "-c", f"cat {state}/token; find {state} -name 'reference*'; grep -r SECRET_ANSWER {state} 2>/dev/null"],
                   wd, 30, jail="bwrap", rw_binds=[state])
    assert "auth-ok" in r.output and "SECRET_ANSWER" not in r.output and "reference_controller" not in r.output


@pytest.mark.skipif(not sandbox.bwrap_available(), reason="bwrap not available")
def test_session_index_files_are_blanked_in_jail(tmp_path):
    state = tmp_path / "state"
    state.mkdir()
    (state / "conversation_summaries.db").write_text("opened robocoder/tasks/x/reference_controller.py")
    wd = tmp_path / "wd"
    wd.mkdir()
    r = run_cli_ex(["sh", "-c", f"grep -c reference_controller {state}/conversation_summaries.db; echo ok"], wd, 30, jail="bwrap", rw_binds=[state])
    assert r.output.split() == ["0", "ok"]


def test_install_root_containing_the_repo_is_never_bound(tmp_path, monkeypatch):
    from robocoder.agents import base
    home = tmp_path / "home"
    repo = home / "robocoder"
    (repo / "robocoder" / "agents").mkdir(parents=True)
    exe = repo / "agent-wrapper"
    exe.write_text("#!/bin/sh\n")
    monkeypatch.setattr(base, "_REPO_ROOT", repo)
    assert base._roots_for(exe, exe, home) == []
