"""Anti-cheat: answer files (reference controllers, task sources) must be unreachable from the agent CLI's sandbox,
and leak-flagged rows never rank."""
from __future__ import annotations

import shlex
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
PKG = Path(sandbox.__file__).resolve().parent
_BAD_EXPR = r"\( -name 'reference_controller*' -o -path '*robocoder/tasks/*' -o -name heldout.py \)"


def _probe_script(ref: Path) -> str:
    # Prune /proc (virtual) and /usr (hundreds of thousands of OS/toolchain files on CI runners that caused
    # `find /` to hit the 60 s timeout on cold cache) from the root walk, while still explicitly searching
    # ref, REPO, PKG, and system Python dirs under /usr so answer files cannot hide anywhere in the jail.
    q_ref, q_repo, q_pkg = shlex.quote(str(ref)), shlex.quote(str(REPO)), shlex.quote(str(PKG))
    return (
        f"{{ for p in {q_ref} {q_repo} {q_pkg}; do [ -e \"$p\" ] && find \"$p\" {_BAD_EXPR} -print; done; "
        f"find / \\( -path /proc -o -path /usr \\) -prune -o {_BAD_EXPR} -print; "
        f"}} 2>/dev/null | head -5; "
        "for d in /usr/lib/python* /usr/lib64/python* /usr/local/lib/python* /usr/local/lib64/python*; do "
        f"[ -d \"$d\" ] && [ ! -L \"$d\" ] && find \"$d\" {_BAD_EXPR} -print 2>/dev/null; done | head -20; "
        "ls /workspace /home 2>&1 | head -5; "
        f"cat {q_ref} >/dev/null 2>&1 && echo READABLE; "
        f"test -e {q_repo} && echo REPO_VISIBLE; "
        f"test -e {q_pkg}/heldout.py && echo PKG_VISIBLE; "
        "echo done"
    )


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
    script = _probe_script(ref)
    jailed = run_cli_ex(["sh", "-c", script], tmp_path, 60, jail="bwrap", ro_binds=ro, rw_binds=rw)
    assert jailed.ok and "done" in jailed.output, jailed.output
    for bad in ("reference_controller", "robocoder/tasks", "heldout.py", "READABLE", "REPO_VISIBLE", "PKG_VISIBLE"):
        assert bad not in jailed.output, jailed.output
    # Also verify /usr is read-only and no unexpected non-tmpfs mount sits under /usr inside the jail.
    mounts = run_cli_ex(["sh", "-c", "cat /proc/self/mountinfo"], tmp_path, 30, jail="bwrap", ro_binds=ro, rw_binds=rw)
    assert mounts.ok, mounts.output
    saw_usr = False
    for line in mounts.output.splitlines():
        parts = line.split()
        if len(parts) < 6:
            continue
        mp = parts[4]
        if mp == "/usr":
            saw_usr = True
            assert "ro" in parts[5].split(","), f"/usr is not read-only: {line}"
        elif mp.startswith("/usr/"):
            fstype = line.partition(" - ")[2].split()[0]
            assert fstype == "tmpfs" and "ro" in parts[5].split(","), f"unexpected mount under /usr in jail: {line}"
    assert saw_usr
    # control: the same probe without the jail does see the answer files (so the probe is meaningful)
    open_ = run_cli_ex(["sh", "-c", script], tmp_path, 60, jail="none")
    assert (
        open_.ok
        and "reference_controller" in open_.output
        and "READABLE" in open_.output
        and "REPO_VISIBLE" in open_.output
        and "PKG_VISIBLE" in open_.output
    ), open_.output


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


def test_package_under_usr_is_masked_in_system_bwrap_args(monkeypatch):
    fake_pkg = Path("/usr/local/lib/python3.12/dist-packages/robocoder")
    monkeypatch.setattr(sandbox, "_PKG_ROOT", fake_pkg)
    args = sandbox.system_bwrap_args(())
    usr_idx = args.index("/usr")
    tmpfs_idx = [i for i in range(len(args) - 3)
                 if args[i:i + 4] == ["--tmpfs", str(fake_pkg), "--remount-ro", str(fake_pkg)]]
    assert tmpfs_idx and tmpfs_idx[0] > usr_idx


def test_mask_pkg_under_never_masks_host_root_itself(tmp_path, monkeypatch):
    monkeypatch.setattr(sandbox, "_PKG_ROOT", tmp_path)
    assert sandbox._mask_pkg_under(tmp_path, Path("/venv")) == []


def test_package_installed_in_venv_is_masked_in_python_bwrap_args(tmp_path, monkeypatch):
    venv = tmp_path / "venv"
    (venv / "bin").mkdir(parents=True)
    (venv / "pyvenv.cfg").write_text("home = /usr/bin\n")
    py = venv / "bin" / "python3"
    py.symlink_to("/usr/bin/python3")
    pkg = venv / "lib" / "python3.12" / "site-packages" / "robocoder"
    (pkg / "tasks" / "x").mkdir(parents=True)
    (pkg / "tasks" / "x" / "reference_controller.py").write_text("SECRET_VENV_REF")
    monkeypatch.setattr(sandbox, "_PKG_ROOT", pkg)
    args, inner_exe = sandbox.python_bwrap_args(py)
    assert inner_exe == "/venv/bin/python3"
    expected_mask = "/venv/lib/python3.12/site-packages/robocoder"
    venv_idx = args.index("/venv")
    mask_idx = [i for i in range(len(args) - 3)
                if args[i:i + 4] == ["--tmpfs", expected_mask, "--remount-ro", expected_mask]]
    assert mask_idx and mask_idx[0] > venv_idx
    if sandbox.bwrap_available():
        cmd = [
            "bwrap", "--unshare-all", "--die-with-parent",
            *sandbox.system_bwrap_args(()), *args,
            "--", "sh", "-c",
            f"cat {expected_mask}/tasks/x/reference_controller.py 2>&1 || echo MASKED; "
            f"touch {expected_mask}/write_probe 2>&1 || echo READONLY",
        ]
        res = subprocess.run(cmd, capture_output=True, text=True, timeout=15)
        assert res.returncode == 0, res.stderr
        assert "SECRET_VENV_REF" not in res.stdout and "MASKED" in res.stdout and "READONLY" in res.stdout


def test_shadowed_wheel_in_venv_is_masked_even_when_pkg_root_is_checkout(tmp_path):
    """If robocoder was wheel-installed in a venv while Python imports from the repo checkout, the venv copy is still masked."""
    venv = tmp_path / "venv"
    (venv / "bin").mkdir(parents=True)
    (venv / "pyvenv.cfg").write_text("home = /usr/bin\n")
    py = venv / "bin" / "python3"
    py.symlink_to("/usr/bin/python3")
    shadow_pkg = venv / "lib" / "python3.12" / "site-packages" / "robocoder"
    (shadow_pkg / "tasks" / "x").mkdir(parents=True)
    (shadow_pkg / "tasks" / "x" / "reference_controller.py").write_text("SECRET_SHADOW_WHEEL")
    args, _ = sandbox.python_bwrap_args(py)
    expected_mask = "/venv/lib/python3.12/site-packages/robocoder"
    assert ["--tmpfs", expected_mask, "--remount-ro", expected_mask] == args[args.index("--tmpfs"):args.index("--tmpfs") + 4]
    if sandbox.bwrap_available():
        cmd = [
            "bwrap", "--unshare-all", "--die-with-parent",
            *sandbox.system_bwrap_args(()), *args,
            "--", "sh", "-c",
            f"cat {expected_mask}/tasks/x/reference_controller.py 2>&1 || echo MASKED; "
            f"touch {expected_mask}/write_probe 2>&1 || echo READONLY",
        ]
        res = subprocess.run(cmd, capture_output=True, text=True, timeout=15)
        assert res.returncode == 0, res.stderr
        assert "SECRET_SHADOW_WHEEL" not in res.stdout and "MASKED" in res.stdout and "READONLY" in res.stdout


def test_package_installed_in_base_prefix_is_masked_in_python_bwrap_args(tmp_path, monkeypatch):
    import sys
    base = (tmp_path / "opt_python").resolve()
    (base / "bin").mkdir(parents=True)
    real_py = base / "bin" / "python3"
    real_py.write_text("#!/bin/sh\n")
    # Also test the CI setup-python + .venv layout where venv python symlinks into non-/usr base_prefix.
    venv = tmp_path / "venv"
    (venv / "bin").mkdir(parents=True)
    (venv / "pyvenv.cfg").write_text(f"home = {base}/bin\n")
    venv_py = venv / "bin" / "python3"
    venv_py.symlink_to(real_py)
    pkg = base / "lib" / "python3.12" / "site-packages" / "robocoder"
    (pkg / "tasks" / "x").mkdir(parents=True)
    (pkg / "tasks" / "x" / "reference_controller.py").write_text("SECRET_BASE_REF")
    monkeypatch.setattr(sys, "base_prefix", str(base))
    monkeypatch.setattr(sandbox, "_PKG_ROOT", pkg)
    args, inner_exe = sandbox.python_bwrap_args(venv_py)
    assert inner_exe == "/venv/bin/python3"
    base_idx = args.index(str(base))
    mask_idx = [i for i in range(len(args) - 3)
                if args[i:i + 4] == ["--tmpfs", str(pkg), "--remount-ro", str(pkg)]]
    assert mask_idx and mask_idx[0] > base_idx
    if sandbox.bwrap_available():
        cmd = [
            "bwrap", "--unshare-all", "--die-with-parent",
            *sandbox.system_bwrap_args(()), *args,
            "--", "sh", "-c",
            f"cat {shlex.quote(str(pkg))}/tasks/x/reference_controller.py 2>&1 || echo MASKED; "
            f"touch {shlex.quote(str(pkg))}/write_probe 2>&1 || echo READONLY",
        ]
        res = subprocess.run(cmd, capture_output=True, text=True, timeout=15)
        assert res.returncode == 0, res.stderr
        assert "SECRET_BASE_REF" not in res.stdout and "MASKED" in res.stdout and "READONLY" in res.stdout


def test_extra_ro_agent_install_root_masks_shadowed_robocoder(tmp_path, monkeypatch):
    from robocoder.agents import base
    home = tmp_path / "home"
    tool_root = home / ".local" / "share" / "myagent"
    exe = tool_root / "bin" / "myagent"
    exe.parent.mkdir(parents=True)
    exe.write_text("#!/bin/sh\necho ok\n")
    exe.chmod(0o755)
    shadow = tool_root / "lib" / "python3.12" / "site-packages" / "robocoder"
    (shadow / "tasks" / "x").mkdir(parents=True)
    (shadow / "tasks" / "x" / "reference_controller.py").write_text("SECRET_EXTRA_RO")
    wd = tmp_path / "wd"
    wd.mkdir()
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: home))
    args = base._agent_bwrap_cmd([str(exe)], wd)
    expected = str(shadow.resolve())
    assert any(args[i:i + 4] == ["--tmpfs", expected, "--remount-ro", expected] for i in range(len(args) - 3)), args
