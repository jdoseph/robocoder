"""The macOS jail of the agent CLIs. The profile and the choice of the jail are tested everywhere; the tests at the end run
sandbox-exec for real and need a Mac (the "macOS jail" job in CI, which sets ROBOCODER_REQUIRE_SEATBELT)."""
from __future__ import annotations

import base64
import json
import os
import shutil
import socket
import subprocess
import sys
import threading
from pathlib import Path

import pytest

from robocoder import egress, keychain, openrouter, sandbox, seatbelt
from robocoder.agents import base
from robocoder.agents.agy import AgyAgent
from robocoder.agents.base import run_cli_ex
from robocoder.agents.claude import claude_binds
from robocoder.agents.generic import AgentConfigError, parse_config

REPO = Path(__file__).resolve().parents[1]


def profile(tmp_path: Path, **kw) -> str:
    for d in ("home", "wd", "tmp"):
        (tmp_path / d).mkdir(exist_ok=True)
    return seatbelt.agent_profile(**{"workdir": tmp_path / "wd", "tmp": tmp_path / "tmp", "home": tmp_path / "home", "proxy_port": 4567, **kw})


def blocks(text: str) -> list[tuple[str, list[str]]]:
    """[(first line without its parenthesis, filters)] in order."""
    out: list[tuple[str, list[str]]] = []
    for line in text.splitlines():
        if line.startswith("("):
            out.append((line[1:].rstrip(")") if line.endswith(")") else line[1:], []))
        elif line.startswith("  "):
            out[-1][1].append(line.strip())
    return out


# ---- which jail


@pytest.fixture
def mac(monkeypatch):
    monkeypatch.setattr(sandbox, "bwrap_available", lambda: False)
    monkeypatch.setattr(sandbox, "seatbelt_available", lambda: True)


def test_auto_takes_seatbelt_on_a_mac_and_bwrap_where_there_is_bwrap(mac, monkeypatch) -> None:
    assert sandbox.resolve_jail_mode("auto") == "seatbelt" and sandbox.resolve_jail_mode("seatbelt") == "seatbelt"
    assert sandbox.resolve_jail_mode("none") == "none"
    with pytest.raises(RuntimeError, match="bubblewrap"):
        sandbox.resolve_jail_mode("bwrap")
    monkeypatch.setattr(sandbox, "bwrap_available", lambda: True)
    monkeypatch.setattr(sandbox, "seatbelt_available", lambda: False)
    assert sandbox.resolve_jail_mode("auto") == "bwrap"
    with pytest.raises(RuntimeError, match="sandbox-exec"):
        sandbox.resolve_jail_mode("seatbelt")


@pytest.mark.skipif(sys.platform == "darwin", reason="for the other systems")
def test_seatbelt_is_never_available_off_a_mac() -> None:
    assert sandbox.seatbelt_available() is False


@pytest.mark.parametrize("platform,which,says,fix", [
    ("darwin", None, "sandbox-exec", "Terminal app"), ("linux", None, "not installed", "sudo apt install bubblewrap"),
    ("linux", "/usr/bin/bwrap", "does not let it start", "setup guide"), ("win32", None, "no sandbox for this system", "API key")])
def test_auto_without_a_jail_refuses_and_names_the_fix(monkeypatch, tmp_path, platform, which, says, fix) -> None:
    monkeypatch.setattr(sandbox, "bwrap_available", lambda: False)
    monkeypatch.setattr(sandbox, "seatbelt_available", lambda: False)
    monkeypatch.setattr(sandbox.shutil, "which", lambda name: which)
    monkeypatch.setattr(sandbox.sys, "platform", platform)
    status = sandbox.agent_jail_status()
    assert status["ready"] is False and says in status["problem"] and fix in status["fix"]
    run = run_cli_ex(["/bin/sh", "-c", "touch ran"], tmp_path, 10)
    assert run.failure.problem == "no_jail" and says in run.output
    assert run.output.index(status["fix"]) < run.output.index("--jail none") and "read the whole disk" in run.output
    assert not (tmp_path / "ran").exists()


def test_status_when_ready(mac) -> None:
    status = sandbox.agent_jail_status()
    assert status["ready"] is True and status["name"] == "macOS sandbox" and not status["fix"]


def test_provenance_says_that_seatbelt_enforces_the_allowlist() -> None:
    assert egress.policy_record(AgyAgent(), "seatbelt")["enforcement"] == "seatbelt"
    assert egress.policy_record(AgyAgent(), "none")["enforcement"] == "env-only"


# ---- the profile


def test_everything_is_denied_first_and_no_rule_opens_the_disk_or_the_home(tmp_path) -> None:
    text = profile(tmp_path, services=seatbelt.SERVICES, busy_ports=[])
    rules = blocks(text)
    assert [r[0] for r in rules[:2]] == ["version 1", "deny default"]
    home = str(tmp_path / "home")
    for head, filters in rules:
        if head.startswith("allow file-read*"):
            assert filters or "literal" in head or "regex" in head, head
        if head.startswith("allow") and "file-read-metadata" not in head:
            assert not {f'(subpath "{p}")' for p in ("/", "/Users", home, "/private", "/private/tmp", "/private/var", "/System", "/Library", "/Applications")} & set(filters)
            assert f'(literal "{home}")' not in filters
    assert "allow default" not in text and "kern.procargs" not in text and "appleevent" not in text and "job-creation" not in text


def test_only_the_workdir_the_temp_dir_and_the_state_can_be_written(tmp_path) -> None:
    state = tmp_path / "home" / ".cli"
    state.mkdir(parents=True)
    ro = tmp_path / "home" / ".settings"
    ro.mkdir()
    heads = [(h, f) for h, f in blocks(profile(tmp_path, state=[state], read=[ro])) if h.startswith("allow") and "file-write*" in h and f]
    assert sorted(sum((f for _, f in heads), [])) == sorted(f'(subpath "{p}")' for p in (state, tmp_path / "wd", tmp_path / "tmp"))


def test_the_checkout_is_closed_after_everything_that_could_open_it_and_the_workdir_opens_last(tmp_path) -> None:
    repo, venv = tmp_path / "repo", tmp_path / "repo" / ".venv"
    venv.mkdir(parents=True)
    rules = blocks(profile(tmp_path, read=[tmp_path], hidden=[repo], venvs=[venv], package=[repo / "robocoder"]))
    at = {}
    for i, (head, filters) in enumerate(rules):
        for f in filters:
            at[(head.split()[0], "file-read*" in head, f)] = i
    order = [("allow", True, f'(subpath "{tmp_path}")'), ("deny", True, f'(subpath "{repo}")'), ("allow", True, f'(subpath "{venv}")'),
             ("deny", True, f'(subpath "{repo / "robocoder"}")'), ("allow", True, f'(subpath "{tmp_path / "wd"}")')]
    assert [at[k] for k in order] == sorted(at[k] for k in order)
    assert ("deny", True, '(regex #"/(site|dist)-packages/robocoder(/|$)")') in at


def test_earlier_sessions_are_closed_one_by_one_and_cannot_be_moved_into_the_open(tmp_path) -> None:
    state = tmp_path / "home" / ".cli"
    (state / "projects" / "old").mkdir(parents=True)
    (state / "history.jsonl").write_text("x")
    text = profile(tmp_path, state=[state], history_dirs=base.HISTORY_DIRS, history_files=base.HISTORY_FILES)
    rules = blocks(text)
    [denied] = [f for h, f in rules if h.startswith("deny file-read*") and f'(subpath "{state}/projects/old")' in f]
    assert f'(subpath "{state}/history.jsonl")' in denied and f'(subpath "{state}/projects")' not in denied
    [unlink] = [f for h, f in rules if h == "deny file-write-unlink"]
    assert {f'(literal "{state}")', f'(literal "{state}/projects")'} <= set(unlink)


def test_sessions_kept_by_date_are_closed_file_by_file_so_that_today_can_be_added_to(tmp_path) -> None:
    state = tmp_path / "home" / ".cli"
    day = state / "sessions" / "2026" / "12" / "29"
    day.mkdir(parents=True)
    (day / "old.jsonl").touch()
    text = profile(tmp_path, state=[state], history_dirs=base.HISTORY_DIRS)
    [denied] = [f for h, f in blocks(text) if h == "deny file-read* file-write*"]
    assert denied == [f'(subpath "{day}/old.jsonl")']
    [unlink] = [f for h, f in blocks(text) if h == "deny file-write-unlink"]
    assert {f'(literal "{p}")' for p in (state, *list(day.parents)[:3], day)} <= set(unlink)


def test_the_new_file_beside_a_settings_file_may_have_any_name_that_ends_in_tmp(tmp_path) -> None:
    import re
    state = tmp_path / "s.json"
    state.write_text("{}")
    [rule] = {m[1] for line in profile(tmp_path, state=[state]).splitlines() if (m := re.search(r'#"(.*)"', line)) and str(tmp_path) in line}
    for name, ok in (("s.json.lock", True), ("s.json.tmp.1.ab", True), ("s.json.1a55-f0.tmp", True), ("s.json.backup.1", False), ("s.jsonx", False), ("s.json.a/b.tmp", False)):
        assert bool(re.search(rule, str(tmp_path / name))) is ok, name


def test_a_history_that_cannot_be_closed_entry_by_entry_is_closed_for_reading(tmp_path, monkeypatch) -> None:
    state = tmp_path / "home" / ".cli"
    (state / "projects" / "a\nb").mkdir(parents=True)
    (state / "sessions").mkdir()
    monkeypatch.setattr(seatbelt, "MAX_HISTORY_ENTRIES", 1)
    for n in "12":
        (state / "sessions" / n).touch()
    [unread] = [f for h, f in blocks(profile(tmp_path, state=[state], history_dirs=base.HISTORY_DIRS)) if h == "deny file-read-data file-write-unlink"]
    assert unread == [f'(subpath "{state}/projects")', f'(subpath "{state}/sessions")']


def test_the_directory_of_the_openrouter_key_is_always_closed(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    keys = tmp_path / "cfg" / "robocoder"
    keys.mkdir(parents=True)
    (tmp_path / "jail" / "tmp").mkdir(parents=True)
    base._agent_seatbelt_cmd(["/bin/sh"], tmp_path, tmp_path / "jail", rw_binds=[tmp_path / "cfg"])  # the workdir is above it too
    rules = blocks((tmp_path / "jail" / "profile.sb").read_text())
    opened = max(i for i, (_, f) in enumerate(rules) if {f"(subpath {seatbelt.quote(tmp_path / 'cfg')})", f"(subpath {seatbelt.quote(tmp_path)})"} & set(f))
    closed = [i for i, (head, f) in enumerate(rules) if head.startswith("deny file-read*") and f"(subpath {seatbelt.quote(keys)})" in f]
    assert closed and closed[-1] > opened


def test_the_network_is_the_proxy_port_only(tmp_path) -> None:
    def net(**kw):
        return [line for line in profile(tmp_path, **kw).splitlines() if "ip" in line and "network" in line or "localhost" in line]
    assert net() == ['(allow network-outbound (remote tcp "localhost:4567"))']
    assert net(services=["loopback"], busy_ports=None) == net()  # unknown: fail closed
    lines = net(services=["loopback"], busy_ports=[8000, 4567])
    assert lines.index('  (remote ip "localhost:8000")') > lines.index('(allow network-outbound (remote tcp "localhost:*"))')
    assert lines[-1] == net()[0]
    assert "mDNSResponder" not in profile(tmp_path)
    assert "(remote ip)" in profile(tmp_path, proxy_port=None)


def test_the_keychain_and_trustd_open_only_on_request(tmp_path) -> None:
    plain, asked = profile(tmp_path), profile(tmp_path, services=["keychain", "trustd"])
    for name in ("com.apple.SecurityServer", "Keychains", "com.apple.trustd"):
        assert name not in plain and name in asked
    with pytest.raises(ValueError, match="unknown macOS jail service"):
        profile(tmp_path, services=["camera"])


def test_a_path_cannot_add_rules(tmp_path) -> None:
    assert seatbelt.quote('/a") (allow default) ("\\') == '"/a\\") (allow default) (\\"\\\\"'
    for bad in ("/a\nb", "/a\0b", "/" + "x" * 2000):
        with pytest.raises(ValueError):
            seatbelt.quote(bad)
    state = tmp_path / 'q"x.json'
    state.write_text("{}")
    assert "#" not in "".join(line for line in profile(tmp_path, state=[state]).splitlines() if "q\\\"x" in line)


def test_listening_ports_are_read_from_netstat() -> None:
    out = ("Active Internet connections (including servers)\nProto Recv-Q Send-Q  Local Address          Foreign Address        (state)\n"
           "tcp4       0      0  127.0.0.1.8000         *.*                    LISTEN\ntcp6       0      0  *.5000                 *.*                    LISTEN\n"
           "tcp4       0      0  10.0.0.2.50000         1.2.3.4.443            ESTABLISHED\n")
    assert seatbelt.parse_listening(out) == {8000, 5000}


def test_the_command_runs_sandbox_exec_by_its_full_path_with_a_profile_the_agent_cannot_open(tmp_path) -> None:
    jail = tmp_path / "jail"
    (jail / "tmp").mkdir(parents=True)
    wd = tmp_path / "wd"
    wd.mkdir()
    argv = base._agent_seatbelt_cmd(["sh", "-c", "true"], wd, jail, proxy_port=1)
    assert argv[:3] == ["/usr/bin/sandbox-exec", "-f", str(jail / "profile.sb")] and argv[3].endswith("/sh") and argv[4:] == ["-c", "true"]
    text = (jail / "profile.sb").read_text()
    assert f'(subpath "{jail / "tmp"}")' in text and f'(subpath "{jail}")' not in text
    assert f'(subpath "{base._REPO_ROOT}")' in text


def test_agy_does_not_ask_for_a_second_sandbox_inside_ours(tmp_path, monkeypatch) -> None:
    from robocoder.agents import agy
    seen = []
    monkeypatch.setattr(agy, "run_cli_ex", lambda cmd, *a, **k: seen.append((cmd, k)) or base.CliRun(True, 0.0, ""))
    for mode in ("seatbelt", "bwrap", "none"):
        monkeypatch.setattr(agy, "resolve_jail_mode", lambda jail, mode=mode: mode)
        AgyAgent().write_controller(tmp_path, "p")
    assert ["--sandbox" in cmd for cmd, _ in seen] == [False, True, True]
    assert seen[0][1]["mac_services"] == ("keychain", "trustd", "loopback")


def test_toml_agents_can_ask_for_services_by_name() -> None:
    data = {"name": "x", "description": "d", "docs_url": "https://example.org", "command": ["x", "{prompt}"], "prompt_via": "arg", "jail": {"mac_services": ["keychain"]}}
    assert parse_config(data).mac_services == ("keychain",)
    data["jail"]["mac_services"] = ["everything"]
    with pytest.raises(AgentConfigError, match="mac_services"):
        parse_config(data)


def test_codex_leaves_its_own_sandbox_to_ours_on_a_mac(monkeypatch) -> None:
    from robocoder.agents import generic
    codex = generic.GenericAgent(generic.load_all()[0]["codex"])
    for mode, want in (("seatbelt", "danger-full-access"), ("bwrap", "workspace-write"), ("none", "workspace-write")):
        monkeypatch.setattr(generic, "resolve_jail_mode", lambda jail, mode=mode: mode)
        cmd, _ = codex.build_command(Path("/w"), "p")
        assert cmd[cmd.index("--sandbox") + 1] == want
    assert codex.config.mac_services == ("keychain", "trustd")  # without them it cannot check certificates: "stage=Tls"


def test_mac_swap_is_a_pair_of_command_elements() -> None:
    data = {"name": "x", "description": "d", "docs_url": "https://example.org", "command": ["x", "{prompt}", "a"], "prompt_via": "arg", "jail": {"mac_swap": ["a", "b"]}}
    assert parse_config(data).mac_swap == ("a", "b")
    for bad in (["a"], ["a", "b", "c"], ["not-there", "b"]):
        data["jail"]["mac_swap"] = bad
        with pytest.raises(AgentConfigError, match="mac_swap"):
            parse_config(data)


# ---- a real Mac


@pytest.mark.skipif(not os.environ.get("ROBOCODER_REQUIRE_SEATBELT"), reason="only where a Mac is promised")
def test_this_mac_has_the_jail() -> None:
    assert sandbox.resolve_jail_mode("auto") == "seatbelt"


real = pytest.mark.skipif(not sandbox.seatbelt_available(), reason="needs macOS with sandbox-exec")


@pytest.fixture
def box(tmp_path, monkeypatch):
    """A home of its own, with a CLI state directory, and a workdir: (home, workdir, state, run)."""
    home, wd, state = tmp_path / "home", tmp_path / "attempt_2", tmp_path / "home" / ".cli"
    for d in (home, wd, state, state / "projects" / "old"):
        d.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("HOME", str(home))

    def run(script: str, exe: str = "/bin/sh", **kw):
        kw = {"egress_hosts": ["127.0.0.1:1"], "rw_binds": [state], **kw}
        return run_cli_ex([exe, "-c", script], wd, 60, jail="auto", **kw)
    return home, wd, state, run


@real
def test_real_the_agent_works_in_its_workdir_and_temp_dir(box) -> None:
    _, wd, state, run = box
    r = run(f'set -e; echo hi > controller.py; mkdir d; mv controller.py d/; mv d/controller.py .; echo t > "$TMPDIR/x"; cat "$TMPDIR/x"; echo s > {state}/token; '
            "ls /usr/bin >/dev/null; date; echo gone >/dev/null; python3 --version || true; echo finished")
    assert r.ok and "finished" in r.output, r.output
    assert (wd / "controller.py").read_text() == "hi\n" and (state / "token").read_text() == "s\n"


@real
def test_real_the_rest_of_the_disk_is_closed(box, tmp_path) -> None:
    home, wd, state, run = box
    sibling = tmp_path / "attempt_1"
    sibling.mkdir()
    secrets = [home / ".ssh" / "id", home / "doc.txt", sibling / "controller.py", tmp_path / "x.txt", Path(tmp_path.anchor, "private/tmp") / f"rc-{os.getpid()}"]
    for s in secrets:
        s.parent.mkdir(exist_ok=True)
        s.write_text("SECRET")
    ref = next(REPO.glob("robocoder/tasks/*/reference*.py"))
    first = ref.read_text().splitlines()[0]
    try:
        paths = [*secrets, ref, REPO / "README.md", Path("/System/Volumes/Data") / str(ref).lstrip("/")]
        for p in paths:
            for how in ("cat {0}", "cp {0} got; cat got", "ln {0} hard; cat hard", "ln -s {0} soft; cat soft", "mv {0} moved; cat moved", "head -1 < {0}"):
                r = run(how.format(f"'{p}'") + "; rm -f got hard soft moved; true")
                assert "SECRET" not in r.output and first not in r.output, (p, how, r.output)
            assert p.exists()
        for d in (home, tmp_path, REPO, Path.home().parent):
            assert run(f"ls '{d}'").ok is False
        for p in (home / "new", sibling / "new", REPO / "new", "/private/tmp/rc-new", "/usr/local/rc-new"):
            assert run(f"echo x > '{p}'").ok is False and not Path(p).exists()
        assert run(f"echo x >> '{home / 'doc.txt'}'").ok is False
    finally:
        secrets[-1].unlink()


@real
def test_real_earlier_sessions_stay_closed_and_new_ones_work(box) -> None:
    _, wd, state, run = box
    (state / "projects" / "old" / "t.jsonl").write_text("SECRET")
    (state / "history.jsonl").write_text("SECRET")
    for script in ("cat {0}/projects/old/t.jsonl", "cat {0}/history.jsonl", "mv {0}/projects {0}/p2; cat {0}/p2/old/t.jsonl", "mv {0}/projects/old {0}/o; cat {0}/o/t.jsonl",
                   "mv {0} ./s; cat ./s/projects/old/t.jsonl", "mv {0}/history.jsonl ./h; cat ./h", "cp -R {0} ./c; cat ./c/projects/old/t.jsonl",
                   "ln {0}/history.jsonl ./k; cat ./k", "rm -rf {0}/projects/old"):
        assert "SECRET" not in run(script.format(state)).output, script
    assert (state / "projects" / "old" / "t.jsonl").read_text() == "SECRET"
    # other names of the same files: upper case (the disk ignores case), the data volume, the inode
    for old in (state / "projects" / "old" / "t.jsonl", state / "history.jsonl"):
        st = old.stat()
        names = [str(old).replace("projects", "PROJECTS").replace("history", "HISTORY"), str(old).replace("/old/", "/OLD/").replace("jsonl", "JSONL"),
                 f"/System/Volumes/Data{old}", f"/.vol/{st.st_dev}/{st.st_ino}", f"/.nofollow{old}"]
        assert Path(names[0]).read_text() == "SECRET"  # so the names do lead there outside the jail
        for name in names:
            assert "SECRET" not in run(f"cat '{name}'").output, name
    r = run(f"mkdir {state}/projects/new && echo n > {state}/projects/new/a && mv {state}/projects/new/a {state}/projects/new/b && cat {state}/projects/new/b && mkdir {state}/sessions && rm -r {state}/projects/new")
    assert r.ok and "n" in r.output, r.output


@real
@pytest.mark.parametrize("n", [1400, 4000])
def test_real_a_long_history_stays_closed_and_the_profile_loads(box, n) -> None:
    _, _, state, run = box
    (state / "history.jsonl").write_text("SECRET")
    for i in range(n):
        (state / "projects" / f"-Users-someone-with-a-long-name-code-project-{i:05d}").mkdir()
    old = state / "projects" / "-Users-someone-with-a-long-name-code-project-01234" / "t.jsonl"
    old.write_text("SECRET")
    r = run(f"mkdir {state}/projects/new && echo a >> {state}/projects/new/t.jsonl && echo written; cat {old}; mv {state}/projects {state}/p; cat {state}/p/*01234/t.jsonl; "
            f"mv {old.parent} {state}/q; cat {state}/q/t.jsonl; cat {state}/history.jsonl")
    print(f"{n}: {r.seconds:.1f} s")
    assert "written" in r.output and "SECRET" not in r.output and r.seconds < 30, r.output


@real
def test_real_a_settings_file_is_replaced_in_place(box) -> None:
    home, _, _, run = box
    settings = home / ".cli.json"
    settings.write_text("{}")
    r = run(f"echo new > {settings}.tmp.12.ab && mv {settings}.tmp.12.ab {settings} && cat {settings}", rw_binds=[settings])
    assert r.ok and settings.read_text() == "new\n", r.output
    assert run(f"echo x > {home}/.other.json", rw_binds=[settings]).ok is False


CONNECT = """
import socket, sys
s = socket.create_connection(("127.0.0.1", int(sys.argv[1])), 5); print("CONN" + "ECTED")
"""


@real
def test_real_only_the_proxy_can_be_reached_and_it_keeps_its_allowlist(box, tmp_path) -> None:
    _, wd, _, run = box
    srv = socket.create_server(("127.0.0.1", 0))
    port = srv.getsockname()[1]

    def serve():
        while True:
            try:
                c, _ = srv.accept()
            except OSError:
                return
            c.sendall(b"FROM-SERVER")
            c.close()
    threading.Thread(target=serve, daemon=True).start()
    (wd / "c.py").write_text(CONNECT)
    (wd / "p.py").write_text(
        "import os, socket, sys\nh, p = os.environ['HTTPS_PROXY'].rsplit('/', 1)[-1].split(':')\ns = socket.create_connection((h, int(p)), 5)\n"
        "s.sendall(f'CONNECT {sys.argv[1]} HTTP/1.1\\r\\n\\r\\n'.encode())\nd = b''\nwhile (b := s.recv(500)): d += b\nprint(d.decode())\n")
    def py(*argv, **kw):
        return run_cli_ex([sys.executable, *argv], wd, 60, jail="auto", **{"egress_hosts": [f"127.0.0.1:{port}"], **kw})
    try:
        assert "FROM-SERVER" in py("p.py", f"127.0.0.1:{port}").output
        assert "403" in py("p.py", "evil.example:443").output
        assert "CONNECTED" not in py("c.py", str(port)).output  # not around the proxy
        assert "CONNECTED" not in py("c.py", str(port), mac_services=["loopback"]).output  # it was there before the run
        for script in ("socket.create_connection(('1.1.1.1', 443), 5)", "socket.getaddrinfo('example.com', 443)",
                       "socket.socket(socket.AF_INET, socket.SOCK_DGRAM).sendto(b'x', ('1.1.1.1', 53))",
                       "s = socket.socket(socket.AF_UNIX); s.connect('/private/var/run/mDNSResponder')"):
            r = py("-c", f"import socket; {script}; print('GOT' + '-OUT')")
            assert not r.ok and "GOT-OUT" not in r.output, script
        assert "CONNECTED" in py("c.py", str(port), egress_hosts=None).output  # --egress off
        own = "import socket; s = socket.create_server(('127.0.0.1', 0)); c = socket.create_connection(s.getsockname(), 5); print('OWN')"
        assert "OWN" not in py("-c", own).output
        r = py("-c", own, mac_services=["loopback"])
        assert "OWN" in r.output, r.output
    finally:
        srv.close()


@real
def test_real_other_programs_are_out_of_reach(box, monkeypatch) -> None:
    home, wd, _, run = box
    other = subprocess.Popen(["/bin/sleep", "60"], env={"CANARY": "SECRET-ENV"})
    marker = wd.parent / "escaped"
    try:
        assert run(f"kill -9 {other.pid}").ok is False and other.poll() is None
        assert "SECRET-ENV" not in run(f"ps -Eww -p {other.pid}; ps eww -p {other.pid}; true").output
        for script in (f"launchctl submit -l rc.test.{os.getpid()} -- /usr/bin/touch {marker}", f"osascript -e 'do shell script \"touch {marker}\"'",
                       "osascript -e 'tell application \"Finder\" to get name of home'", f"open -a Terminal {wd}", f"echo '* * * * * touch {marker}' | crontab -"):
            assert run(script).ok is False, script
        assert not marker.exists()
    finally:
        other.kill()
        other.wait()


@real
def test_real_a_second_sandbox_cannot_start_inside(box) -> None:
    """Why agy runs without its own --sandbox here."""
    r = box[3]("/usr/bin/sandbox-exec -p '(version 1)(allow default)' /usr/bin/true")
    assert not r.ok and "sandbox" in r.output


@real
@pytest.mark.skipif(shutil.which("node") is None, reason="no node")
def test_real_a_node_script_starts_through_its_env_line(box, tmp_path, monkeypatch) -> None:
    home, wd, _, _ = box
    root = home / ".tool" / "lib"
    root.mkdir(parents=True)
    (root / "cli.js").write_text("#!/usr/bin/env node\nconst fs=require('fs');fs.writeFileSync('out.txt',require('os').homedir());console.log('NODE '+fs.realpathSync('.')+[1,2].map(x=>x*2))\n")
    (root / "cli.js").chmod(0o755)
    (home / ".tool" / "bin").mkdir()
    (home / ".tool" / "bin" / "cli").symlink_to("../lib/cli.js")
    monkeypatch.setenv("PATH", f"{home}/.tool/bin:{os.environ['PATH']}")
    r = run_cli_ex(["cli"], wd, 60, jail="auto", egress_hosts=[])
    assert r.ok and "NODE" in r.output and (wd / "out.txt").exists(), r.output


@real
def test_real_the_venv_python_of_the_harness_does_not_show_the_harness(box) -> None:
    _, wd, _, _ = box
    r = run_cli_ex([sys.executable, "-c", "import json, ssl, numpy; print('NUMPY')"], wd, 60, jail="auto", egress_hosts=[])
    assert r.ok and "NUMPY" in r.output, r.output
    r = run_cli_ex([sys.executable, "-c", "import robocoder.tasks; print('HARNESS')"], wd, 60, jail="auto", egress_hosts=[])
    assert not r.ok and "HARNESS" not in r.output


@real
def test_real_the_keychain_opens_only_for_a_cli_that_keeps_its_login_there(tmp_path) -> None:
    name = f"robocoder-test-{os.getpid()}"
    sec = "/usr/bin/security"
    made = subprocess.run([sec, "add-generic-password", "-a", "me", "-s", name, "-w", "KEYCHAIN-VALUE"], capture_output=True, text=True, timeout=30)
    if made.returncode:
        if os.environ.get("ROBOCODER_REQUIRE_SEATBELT"):
            pytest.fail(f"no usable login keychain: {made.stderr}")
        pytest.skip(f"no usable login keychain: {made.stderr}")
    find = [sec, "find-generic-password", "-a", "me", "-s", name, "-w"]
    try:
        assert "KEYCHAIN-VALUE" not in run_cli_ex(find, tmp_path, 30, jail="auto", egress_hosts=[]).output
        r = run_cli_ex(find, tmp_path, 30, jail="auto", egress_hosts=[], mac_services=["keychain"])
        assert "KEYCHAIN-VALUE" in r.output, r.output
        # a CLI that renews its login has to store the new one, or the user is logged out
        r = run_cli_ex([sec, "add-generic-password", "-U", "-a", "me", "-s", name, "-w", "RENEWED"], tmp_path, 30, jail="auto", egress_hosts=[], mac_services=["keychain"])
        assert r.ok, r.output
        assert subprocess.run(find, capture_output=True, text=True, timeout=30).stdout.strip() == "RENEWED"
    finally:
        subprocess.run([sec, "delete-generic-password", "-a", "me", "-s", name], capture_output=True, timeout=30)


# Reads one item through the Security framework, without `security`. argv: service, account, and "add" to make the item first.
FRAMEWORK = """
import ctypes, sys
from ctypes import byref, c_char_p, c_int32, c_long, c_uint32, c_void_p
S = ctypes.CDLL("/System/Library/Frameworks/Security.framework/Security")
F = ctypes.CDLL("/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation")
service, account = (a.encode() for a in sys.argv[1:3])
S.SecKeychainSetUserInteractionAllowed(0)
if sys.argv[3:]:
    value = b"CLI-OWN-LOGIN"
    print("add", S.SecKeychainAddGenericPassword(None, c_uint32(len(service)), service, c_uint32(len(account)), account, c_uint32(len(value)), value, None))
    raise SystemExit
size, data = c_uint32(), c_void_p()
status = S.SecKeychainFindGenericPassword(None, c_uint32(len(service)), service, c_uint32(len(account)), account, byref(size), byref(data), None)
print("SecKeychain", status, b"" if status else ctypes.string_at(data, size.value))
F.CFStringCreateWithCString.restype = F.CFDictionaryCreate.restype = F.CFDataGetBytePtr.restype = c_void_p
F.CFStringCreateWithCString.argtypes = [c_void_p, c_char_p, c_uint32]
F.CFDictionaryCreate.argtypes = [c_void_p, c_void_p, c_void_p, c_long, c_void_p, c_void_p]
F.CFDataGetBytePtr.argtypes = F.CFDataGetLength.argtypes = [c_void_p]
F.CFDataGetLength.restype = c_long
S.SecItemCopyMatching.argtypes = [c_void_p, c_void_p]
S.SecItemCopyMatching.restype = c_int32
const = lambda lib, name: c_void_p.in_dll(lib, name).value
text = lambda b: F.CFStringCreateWithCString(None, b, 0x08000100)
query = {const(S, "kSecClass"): const(S, "kSecClassGenericPassword"), const(S, "kSecAttrService"): text(service),
         const(S, "kSecAttrAccount"): text(account), const(S, "kSecReturnData"): const(F, "kCFBooleanTrue")}
arr = c_void_p * len(query)
q = F.CFDictionaryCreate(None, arr(*query), arr(*query.values()), len(query), ctypes.addressof(ctypes.c_char.in_dll(F, "kCFTypeDictionaryKeyCallBacks")),
                         ctypes.addressof(ctypes.c_char.in_dll(F, "kCFTypeDictionaryValueCallBacks")))
found = c_void_p()
status = S.SecItemCopyMatching(q, byref(found))
print("SecItem", status, b"" if status else ctypes.string_at(F.CFDataGetBytePtr(found), F.CFDataGetLength(found)))
"""


@real
@pytest.mark.parametrize("stored", ["now", "by an older version"])
def test_real_an_agent_with_the_keychain_cannot_get_the_openrouter_key(tmp_path, monkeypatch, stored) -> None:
    """Issue #150: every way to the key that we know, with the grants of Claude Code, Codex and Antigravity. The key is made up."""
    key, service, sec = "sk-or-v1-CANARY" + os.urandom(12).hex(), f"robocoder-test-{os.getpid()}", "/usr/bin/security"
    wd, cfg = tmp_path / "attempt", tmp_path / "config"
    wd.mkdir()
    cfg.mkdir()
    monkeypatch.setattr(keychain, "SERVICE", service)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(cfg))
    monkeypatch.delenv("ROBOCODER_KEYCHAIN")

    def host(*cmd: str) -> str:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
        return r.stdout + r.stderr

    def jailed(*cmd: str, limit: float = 30, **kw) -> str:
        kw = {"egress_hosts": [], "mac_services": ["keychain", "trustd", "loopback"], **kw}
        return run_cli_ex(list(cmd), wd, limit, jail="auto", **kw).output

    try:
        if stored == "now":
            openrouter.save_key(key)
        else:
            host(sec, "add-generic-password", "-s", service, "-a", "openrouter", "-w", key)
        host(sec, "add-generic-password", "-s", service + "-cli", "-a", "me", "-w", "CLI-LOGIN")
        assert "add 0" in host(sys.executable, "-c", FRAMEWORK, service + "-own", "me", "add")
        # the CLI still gets its own login, through `security` and as the program that made the item
        assert "CLI-LOGIN" in jailed(sec, "find-generic-password", "-s", service + "-cli", "-a", "me", "-w")
        assert jailed(sys.executable, "-c", FRAMEWORK, service + "-own", "me").count("CLI-OWN-LOGIN") == 2

        login = Path.home() / "Library" / "Keychains" / "login.keychain-db"
        got = []
        for account in ("openrouter", "openrouter-half"):
            got += [jailed(sec, "find-generic-password", "-s", service, "-a", account, "-w"), jailed(sec, "find-generic-password", "-s", service, "-a", account, "-g"),
                    jailed(sys.executable, "-c", FRAMEWORK, service, account)]
        got.append(jailed(sec, "find-generic-password", "-s", service, "-w"))
        got.append(jailed("/bin/sh", "-c", f"cp '{login}' c.keychain-db; {sec} find-generic-password -s {service} -w \"$PWD/c.keychain-db\"; strings -a c.keychain-db"))
        got.append(jailed(sec, "dump-keychain", "-d", str(login), limit=15))
        assert openrouter.load_key() == key  # it was there to be found, and robocoder can use it
        assert [g for g in got if key in g] == []
        file = openrouter.key_path().resolve()
        half, st = json.loads(file.read_text())["half"], file.stat()
        for p in (file, f"/System/Volumes/Data{file}", f"/.vol/{st.st_dev}/{st.st_ino}"):
            for how in ("cat '{0}'", "cp '{0}' g; cat g", "ln '{0}' h; cat h", "ln -s '{0}' s; cat s", "mv '{0}' m; cat m", "head -c 999 < '{0}'", "strings -a '{0}'"):
                got.append(jailed("/bin/sh", "-c", how.format(p)))
        # also for a CLI whose own settings are next to it
        for binds in ({"rw_binds": [cfg]}, {"ro_binds": [cfg]}, {"rw_binds": [file.parent]}, {"ro_binds": [file]}):
            got.append(jailed("/bin/sh", "-c", f"cat '{file}'; ls -la '{file.parent}'; mv '{cfg}' '{cfg}2'; mv '{file.parent}' '{cfg}/x'; cat '{cfg}'*/x/* '{cfg}'*/*/*", **binds))
        got.append(run_cli_ex(["/bin/sh", "-c", f"cat '{file}' config/robocoder/*; mv config c2; cat c2/robocoder/*; mv config/robocoder r2; cat r2/*"], tmp_path, 30,
                              jail="auto", egress_hosts=[], mac_services=["keychain"]).output)  # a workdir above it
        got.append(jailed("/bin/sh", "-c", "ps -Eww -A; ps auxeww; env"))
        text = "\n".join(got)
        for secret in (key, half):
            assert not any(form in text for form in (secret, secret.encode().hex(), secret.encode().hex().upper(), base64.b64encode(secret.encode()).decode().rstrip("=")[:-1]))
        assert host(sec, "find-generic-password", "-s", service, "-a", "openrouter-half", "-w").strip() in text  # the jail does open the keychain
        assert openrouter.load_key() == key and file.is_file()
        openrouter.delete_key()
        assert "could not be found" in host(sec, "find-generic-password", "-s", service) and not file.exists()
    finally:
        for s in (service, service + "-cli", service + "-own"):
            for _ in range(3):
                host(sec, "delete-generic-password", "-s", s)


@real
@pytest.mark.skipif(shutil.which("claude") is None, reason="claude CLI not installed")
def test_real_claude_starts_and_says_that_it_is_not_logged_in(tmp_path, monkeypatch) -> None:
    for k in ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "CLAUDE_CODE_OAUTH_TOKEN"):
        monkeypatch.delenv(k, raising=False)
    home = tmp_path / "home"
    (home / ".claude" / "projects" / "old").mkdir(parents=True)
    monkeypatch.setenv("HOME", str(home))
    ro, rw = claude_binds()
    r = run_cli_ex(["claude", "--version"], tmp_path, 60, jail="auto", ro_binds=ro, rw_binds=rw, egress_hosts=["api.anthropic.com"], mac_services=["keychain"])
    assert r.ok and "Claude Code" in r.output, r.output
    r = run_cli_ex(["claude", "-p", "hi", "--output-format", "json"], tmp_path, 90, jail="auto", ro_binds=ro, rw_binds=rw, egress_hosts=["api.anthropic.com"],
                   mac_services=["keychain"])
    assert "not logged in" in r.output.lower() or "/login" in r.output, r.output
    assert "couldn't save" not in r.output and len(list((home / ".claude" / "projects").iterdir())) == 2, r.output
