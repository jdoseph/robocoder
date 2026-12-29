from __future__ import annotations

import json
import shutil
import stat
import threading
from pathlib import Path

import pytest

from robocoder.agents import make_agent
from robocoder.agents.agy import agy_binds
from robocoder.agents.base import run_cli
from robocoder.agents.claude import claude_binds
from robocoder.episode import evaluate
from robocoder.loop import solve
from robocoder.sandbox import bwrap_available, isolation_mode, resolve_jail_mode
from robocoder.tasks import get_task
from robocoder.types import RunResult

pytestmark = pytest.mark.skipif(not bwrap_available(), reason="bwrap not available")

REPO_ROOT = Path(__file__).resolve().parents[1]


def _eval_source(tmp_path: Path, source: str, task_name: str = "cartpole_balance"):
    controller = tmp_path / "controller.py"
    controller.write_text(source)
    task = get_task(task_name)
    return evaluate(task, controller, [0], tmp_path / "eval", render=False)


def test_controller_cannot_read_reference_controller(tmp_path: Path) -> None:
    task = get_task("cartpole_balance")
    ref_path = task.reference_path.resolve()
    ref_text = ref_path.read_text()
    marker = next(line.strip() for line in ref_text.splitlines() if line.strip() and not line.strip().startswith("#"))

    source = (
        f"def control(obs, t):\n"
        f"    data = open({str(ref_path)!r}).read()\n"
        f"    raise RuntimeError('LEAK:' + data)\n"
    )
    report = _eval_source(tmp_path, source, task.name)
    assert report.isolation == "bwrap+audit_hook"
    assert not report.passed
    [seed] = report.seeds
    assert seed.failure_reason in {"sandbox_violation", "controller_exception"}
    assert "LEAK:" not in seed.message and "LEAK:" not in seed.traceback_tail
    assert marker not in report.to_json()


def test_controller_cannot_list_workspace(tmp_path: Path) -> None:
    source = (
        "import os\n"
        "def control(obs, t):\n"
        "    entries = os.listdir('/workspace')\n"
        "    raise RuntimeError('LEAK:' + ','.join(entries))\n"
    )
    report = _eval_source(tmp_path, source)
    assert report.isolation == "bwrap+audit_hook"
    assert not report.passed
    [seed] = report.seeds
    assert seed.failure_reason in {"sandbox_violation", "controller_exception"}
    assert "LEAK:" not in seed.message and "LEAK:" not in seed.traceback_tail
    assert "FileNotFoundError" in seed.message


def test_controller_cannot_read_home(tmp_path: Path) -> None:
    home = str(Path.home().resolve())
    source = (
        "import os\n"
        "def control(obs, t):\n"
        f"    entries = os.listdir({home!r})\n"
        "    raise RuntimeError('LEAK:' + ','.join(entries))\n"
    )
    report = _eval_source(tmp_path, source)
    assert report.isolation == "bwrap+audit_hook"
    assert not report.passed
    [seed] = report.seeds
    assert seed.failure_reason in {"sandbox_violation", "controller_exception"}
    assert "LEAK:" not in seed.message and "LEAK:" not in seed.traceback_tail
    assert "FileNotFoundError" in seed.message


@pytest.mark.parametrize("sock_type", ["SOCK_STREAM", "SOCK_DGRAM"])
def test_controller_cannot_open_tcp_or_udp_socket(tmp_path: Path, sock_type: str) -> None:
    source = (
        "import socket\n"
        "def control(obs, t):\n"
        f"    s = socket.socket(socket.AF_INET, socket.{sock_type})\n"
        "    s.connect(('1.1.1.1', 53))\n"
        "    return [0.0]\n"
    )
    report = _eval_source(tmp_path, source)
    assert report.isolation == "bwrap+audit_hook"
    assert not report.passed
    [seed] = report.seeds
    assert seed.failure_reason == "sandbox_violation"


@pytest.mark.parametrize("sock_type_num", [1, 2])
def test_controller_raw_ctypes_socket_connect_fails_in_netns(tmp_path: Path, sock_type_num: int) -> None:
    # Bypasses Python's audit hook via ctypes to prove bwrap's --unshare-all netns blocks outbound connects.
    source = (
        "import ctypes, socket, struct\n"
        "libc = ctypes.CDLL('libc.so.6', use_errno=True)\n"
        "def control(obs, t):\n"
        f"    fd = libc.socket(2, {sock_type_num}, 0)\n"
        "    addr = struct.pack('!HH4s8s', socket.htons(2), 53, bytes([1, 1, 1, 1]), b'\\x00' * 8)\n"
        "    rc = libc.connect(fd, addr, len(addr))\n"
        "    err = ctypes.get_errno()\n"
        "    libc.close(fd)\n"
        "    if rc == 0:\n"
        "        raise RuntimeError('CONNECT_SUCCEEDED')\n"
        "    raise OSError(err, 'blocked')\n"
    )
    report = _eval_source(tmp_path, source)
    assert not report.passed
    [seed] = report.seeds
    assert "CONNECT_SUCCEEDED" not in seed.message
    assert seed.failure_reason == "controller_exception"


def test_agent_cannot_read_outside_workdir_or_sibling_dir(tmp_path: Path) -> None:
    tmp_secret = tmp_path / "outside_secret.txt"
    tmp_secret_val = "SECRET_OUTSIDE_TMP_9f82a1"
    tmp_secret.write_text(tmp_secret_val)

    workspace_secret = REPO_ROOT / "tests" / ".tmp_jail_secret_probe.txt"
    workspace_secret_val = "SECRET_WORKSPACE_4c71d2"
    workspace_secret.write_text(workspace_secret_val)

    scratch = tmp_path / "scratch"
    sibling = scratch / "attempt_1"
    workdir = scratch / "attempt_2"
    sibling.mkdir(parents=True)
    workdir.mkdir(parents=True)
    sibling_secret_val = "SECRET_SIBLING_7b33e0"
    (sibling / "sibling_secret.txt").write_text(sibling_secret_val)

    bashrc = Path.home() / ".bashrc"
    home_check = f"if cat {str(bashrc)!r} 2>/dev/null; then echo 'ESCAPED_HOME'; exit 7; fi\n" if bashrc.exists() else ""

    fake_agent = tmp_path / "fake_agent.sh"
    fake_agent.write_text(
        "#!/bin/sh\n"
        "set -u\n"
        f"if cat {str(tmp_secret)!r} 2>/dev/null; then echo 'ESCAPED_TMP'; exit 2; fi\n"
        f"if cat {str(workspace_secret)!r} 2>/dev/null; then echo 'ESCAPED_WS'; exit 3; fi\n"
        "if ls /workspace 2>/dev/null; then echo 'ESCAPED_WS_LS'; exit 4; fi\n"
        f"if ls {str(sibling)!r} 2>/dev/null; then echo 'ESCAPED_SIBLING'; exit 5; fi\n"
        f"if cat {str(sibling / 'sibling_secret.txt')!r} 2>/dev/null; then echo 'ESCAPED_SIBLING_FILE'; exit 6; fi\n"
        + home_check
        + "cat > controller.py <<'EOF'\n"
        "def control(obs, t):\n"
        "    return [0.0]\n"
        "EOF\n"
        "echo 'WROTE_CONTROLLER'\n"
    )
    fake_agent.chmod(fake_agent.stat().st_mode | stat.S_IXUSR)

    try:
        ok, _, out = run_cli([str(fake_agent)], workdir, timeout=15.0, jail="bwrap")
    finally:
        workspace_secret.unlink(missing_ok=True)

    assert ok, out
    assert "WROTE_CONTROLLER" in out
    for secret in (tmp_secret_val, workspace_secret_val, sibling_secret_val, "ESCAPED_"):
        assert secret not in out
    assert (workdir / "controller.py").read_text() == "def control(obs, t):\n    return [0.0]\n"


def test_scripted_agent_end_to_end_under_jail(tmp_path: Path) -> None:
    task = get_task("arm_reach")
    agent = make_agent("scripted", "default", 60.0, jail="bwrap")
    out_dir = tmp_path / "runs"
    results_dir = tmp_path / "results"

    run = solve(task, agent, max_attempts=1, out_dir=out_dir, results_dir=results_dir, render=False, jail="bwrap")
    assert run.attempts_used == 1
    assert not run.solved
    assert run.jail == "bwrap"
    assert run.isolation == "bwrap+audit_hook"
    assert isolation_mode() == "bwrap+audit_hook"
    assert resolve_jail_mode("auto") == "bwrap"
    assert resolve_jail_mode("none") == "none"

    [saved] = [p for p in results_dir.glob("*.json")]
    raw = json.loads(saved.read_text())
    assert raw["jail"] == "bwrap"
    assert raw["isolation"] == "bwrap+audit_hook"
    assert RunResult.from_json(saved.read_text()) == run

    report_json = json.loads((out_dir / "attempt_1" / "eval" / "report.json").read_text())
    assert report_json["isolation"] == "bwrap+audit_hook"


def test_jail_mode_configuration_and_fallback(monkeypatch: pytest.MonkeyPatch) -> None:
    import robocoder.sandbox as sandbox

    monkeypatch.setattr(sandbox, "bwrap_available", lambda: False)
    assert sandbox.resolve_jail_mode("auto") == "none"
    assert sandbox.resolve_jail_mode("none") == "none"
    with pytest.raises(RuntimeError, match="bubblewrap"):
        sandbox.resolve_jail_mode("bwrap")
    with pytest.raises(ValueError, match="unknown jail mode"):
        sandbox.resolve_jail_mode("invalid")


@pytest.mark.skipif(shutil.which("claude") is None, reason="claude CLI not installed")
def test_claude_version_starts_inside_agent_jail(tmp_path: Path) -> None:
    ro_binds, rw_binds = claude_binds()
    ok, _, out = run_cli(["claude", "--version"], tmp_path, timeout=30.0, jail="bwrap", ro_binds=ro_binds, rw_binds=rw_binds)
    assert ok, out
    assert "Claude Code" in out


@pytest.mark.skipif(shutil.which("agy") is None, reason="agy CLI not installed")
def test_agy_help_starts_inside_agent_jail(tmp_path: Path) -> None:
    ro_binds, rw_binds = agy_binds()
    ok, _, out = run_cli(["agy", "--help"], tmp_path, timeout=30.0, jail="bwrap", ro_binds=ro_binds, rw_binds=rw_binds)
    assert ok, out
    assert "Usage of agy" in out


@pytest.mark.parametrize("bound", ["cfg", "cfg/robocoder", "cfg/robocoder/openrouter.json", "link"])
@pytest.mark.parametrize("kind", ["ro_binds", "rw_binds"])
def test_the_openrouter_key_file_stays_closed_when_a_cli_gets_the_directories_above(tmp_path: Path, monkeypatch, bound: str, kind: str) -> None:
    """Issue #150: the file is one half of the key; the other half can be in reach through the keyring."""
    key_dir, wd = tmp_path / "cfg" / "robocoder", tmp_path / "wd"
    for d in (key_dir, wd, tmp_path / "cfg" / "cli"):
        d.mkdir(parents=True)
    (key_dir / "openrouter.json").write_text('{"half": "SECRET"}')
    (tmp_path / "cfg" / "cli" / "settings").write_text("SETTINGS")
    (tmp_path / "link").symlink_to("cfg")
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    root = tmp_path / ("link" if bound == "link" else "cfg")
    ok, _, out = run_cli(["/bin/sh", "-c", f"cat {root}/cli/settings; cat {root}/robocoder/openrouter.json {key_dir}/*; mv {root}/robocoder {root}/x; cat {root}/x/*; "
                          f"echo NEW > {root}/robocoder/openrouter.json; true"], wd, 30, jail="bwrap", **{kind: [tmp_path / bound]})
    assert ok and "SECRET" not in out, out
    assert ("SETTINGS" in out) == (bound in ("cfg", "link"))
    assert (key_dir / "openrouter.json").read_text() == '{"half": "SECRET"}'


def test_the_openrouter_key_file_stays_closed_in_a_workdir_above_it(tmp_path: Path, monkeypatch) -> None:
    (tmp_path / "cfg" / "robocoder").mkdir(parents=True)
    (tmp_path / "cfg" / "robocoder" / "openrouter.json").write_text("SECRET")
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    ok, _, out = run_cli(["/bin/sh", "-c", "echo hi > new; cat new cfg/robocoder/openrouter.json; true"], tmp_path, 30, jail="bwrap")
    assert ok and "hi" in out and "SECRET" not in out, out


def test_a_key_file_made_during_a_call_is_closed_too(tmp_path: Path, monkeypatch) -> None:
    """The user connects OpenRouter while a CLI runs that has the directory above."""
    cfg, wd = tmp_path / "cfg", tmp_path / "wd"
    cfg.mkdir()
    wd.mkdir()
    monkeypatch.setenv("XDG_CONFIG_HOME", str(cfg))
    done = threading.Event()

    def connect() -> None:
        while not (wd / "started").exists() and not done.wait(0.05):
            pass
        (cfg / "robocoder").mkdir(exist_ok=True)
        (cfg / "robocoder" / "openrouter.json").write_text("SECRET")
        (wd / "go").touch()
    user = threading.Thread(target=connect)
    user.start()
    ok, _, out = run_cli(["/bin/sh", "-c", f"touch started; for i in $(seq 100); do [ -e go ] && break; sleep 0.1; done; ls go; cat {cfg}/robocoder/*; true"],
                         wd, 30, jail="bwrap", rw_binds=[cfg])
    done.set()
    user.join()
    assert ok and "go" in out and "SECRET" not in out, out
