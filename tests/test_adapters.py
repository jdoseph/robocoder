from __future__ import annotations

import json
import os
import stat
import textwrap
from pathlib import Path

import pytest

from robocoder import cli
from robocoder.agents import available_agent_names, make_agent
from robocoder.agents.base import run_cli
from robocoder.agents.generic import (
    AgentConfigError,
    GenericAgent,
    load_all,
    load_config_file,
    parse_config,
    parse_model,
    parse_usage,
)
from robocoder.loop import detect_agent_limit, solve
from robocoder.tasks import get_task

GOOD = textwrap.dedent(
    """\
    name = "fake"
    description = "fake cli"
    docs_url = "https://example.com/docs"
    command = ["fakecli", "{prompt}"]
    """
)


def write_cli(directory: Path, name: str, body: str) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / name
    path.write_text("#!/bin/bash\n" + textwrap.dedent(body))
    path.chmod(path.stat().st_mode | stat.S_IXUSR)
    return path


def toml_agent(agents_dir: Path, extra: str = "", *, command: str = '["fakecli", "{prompt}"]', name: str = "fake") -> Path:
    agents_dir.mkdir(parents=True, exist_ok=True)
    path = agents_dir / f"{name}.toml"
    # top-level keys must precede tables, so `extra` is split on a marker
    head, _, tables = extra.partition("#TABLES\n")
    path.write_text(
        f'name = "{name}"\ndescription = "fake cli"\ndocs_url = "https://example.com/docs"\n'
        f"command = {command}\n{head}\n{tables}"
    )
    return path


@pytest.fixture
def env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    bin_dir = tmp_path / "bin"
    agents_dir = tmp_path / "agents"
    bin_dir.mkdir()
    agents_dir.mkdir()
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setenv("ROBOCODER_AGENTS_DIR", str(agents_dir))
    monkeypatch.chdir(tmp_path)  # the version probe runs a fake CLI here, and some of them write controller.py
    return bin_dir, agents_dir


def make(name: str, model: str = "default", timeout: float | None = 20.0) -> GenericAgent:
    agent = make_agent(name, model, timeout, jail="none")
    assert isinstance(agent, GenericAgent)
    return agent


def workdir_for(tmp_path: Path) -> Path:
    wd = tmp_path / "wd"
    wd.mkdir()
    (wd / "controller.py").write_text("# stub\n")
    return wd


# ------------------------------------------------------------------ run_cli


def test_run_cli_stdin_text(tmp_path: Path) -> None:
    ok, _, out = run_cli(["cat"], tmp_path, 10, jail="none", stdin_text="hello stdin")
    assert ok and "hello stdin" in out


# ----------------------------------------------------------- running agents


def test_success_edits_controller_prompt_via_arg(env, tmp_path: Path) -> None:
    bin_dir, agents_dir = env
    write_cli(bin_dir, "fakecli", 'echo "$1" > got_prompt.txt\necho "def control(obs, t): return [0.0]" > controller.py\n')
    toml_agent(agents_dir)
    wd = workdir_for(tmp_path)
    res = make("fake").write_controller(wd, "PROMPT TEXT {workdir}")
    assert res.ok
    assert "def control" in (wd / "controller.py").read_text()
    assert (wd / "got_prompt.txt").read_text().strip() == "PROMPT TEXT {workdir}"  # not re-substituted
    assert res.log_path == wd / "agent.log"


def test_prompt_via_stdin(env, tmp_path: Path) -> None:
    bin_dir, agents_dir = env
    write_cli(bin_dir, "fakecli", "cat > got_stdin.txt\n")
    toml_agent(agents_dir, 'prompt_via = "stdin"', command='["fakecli", "-"]')
    wd = workdir_for(tmp_path)
    assert make("fake").write_controller(wd, "via stdin please").ok
    assert (wd / "got_stdin.txt").read_text() == "via stdin please"


def test_prompt_via_file(env, tmp_path: Path) -> None:
    bin_dir, agents_dir = env
    write_cli(bin_dir, "fakecli", 'cp "$1" copy.txt\n')
    toml_agent(agents_dir, 'prompt_via = "file"', command='["fakecli", "{prompt_file}"]')
    wd = workdir_for(tmp_path)
    assert make("fake").write_controller(wd, "via file please").ok
    assert (wd / "copy.txt").read_text() == "via file please"


def test_model_args_inserted_only_for_explicit_model(env, tmp_path: Path) -> None:
    bin_dir, agents_dir = env
    write_cli(bin_dir, "fakecli", 'echo "$@" > argv.txt\n')
    toml_agent(
        agents_dir,
        'model_args = ["--model", "{model}"]\ndefault_model = "vendor-default"',
        command='["fakecli", "{prompt}", "{model_args}", "--last"]',
    )
    wd = workdir_for(tmp_path)
    default_agent = make("fake")
    assert default_agent.model == "default"
    default_agent.write_controller(wd, "p")
    assert (wd / "argv.txt").read_text().split() == ["p", "--last"]

    wd2 = tmp_path / "wd2"
    wd2.mkdir()
    explicit = make("fake", "big-model")
    assert explicit.model == "big-model"
    explicit.write_controller(wd2, "p")
    assert (wd2 / "argv.txt").read_text().split() == ["p", "--model", "big-model", "--last"]


def test_model_args_appended_without_marker(env, tmp_path: Path) -> None:
    bin_dir, agents_dir = env
    write_cli(bin_dir, "fakecli", 'echo "$@" > argv.txt\n')
    toml_agent(agents_dir, 'model_args = ["-m", "{model}"]')
    wd = workdir_for(tmp_path)
    make("fake", "m1").write_controller(wd, "p")
    assert (wd / "argv.txt").read_text().split() == ["p", "-m", "m1"]


def test_nonzero_failure(env, tmp_path: Path) -> None:
    bin_dir, agents_dir = env
    write_cli(bin_dir, "fakecli", 'echo boom >&2\nexit 3\n')
    toml_agent(agents_dir)
    wd = workdir_for(tmp_path)
    res = make("fake").write_controller(wd, "p")
    assert not res.ok
    assert "boom" in res.log_path.read_text()
    assert detect_agent_limit(res.log_path.read_text()) is None


def test_timeout(env, tmp_path: Path) -> None:
    bin_dir, agents_dir = env
    write_cli(bin_dir, "fakecli", "sleep 30\n")
    toml_agent(agents_dir, "timeout = 5")
    wd = workdir_for(tmp_path)
    res = make("fake", timeout=0.5).write_controller(wd, "p")
    assert not res.ok
    assert res.seconds < 10
    assert "timed out" in res.log_path.read_text()


def test_timeout_default_comes_from_config(env) -> None:
    _, agents_dir = env
    toml_agent(agents_dir, "timeout = 42")
    assert make_agent("fake", "default", None, jail="none").timeout == 42.0


def test_rate_limit_text_exit_code_and_custom_pattern(env, tmp_path: Path) -> None:
    bin_dir, agents_dir = env
    toml_agent(agents_dir, 'timeout = 20\n#TABLES\n[rate_limit]\npatterns = ["slow\\\\s+down"]\nexit_codes = [75]\n')
    agent = make("fake")

    write_cli(bin_dir, "fakecli", 'echo "Error: rate limit reached" >&2\nexit 1\n')
    wd = workdir_for(tmp_path)
    log = agent.write_controller(wd, "p").log_path.read_text()
    assert detect_agent_limit(log, agent.limit_patterns) is not None

    write_cli(bin_dir, "fakecli", "echo quiet\nexit 75\n")
    wd2 = tmp_path / "wd2"
    wd2.mkdir()
    res = agent.write_controller(wd2, "p")
    assert not res.ok
    assert detect_agent_limit(res.log_path.read_text()) is not None
    # exit 76 is not configured
    write_cli(bin_dir, "fakecli", "echo quiet\nexit 76\n")
    wd3 = tmp_path / "wd3"
    wd3.mkdir()
    assert detect_agent_limit(agent.write_controller(wd3, "p").log_path.read_text(), agent.limit_patterns) is None

    write_cli(bin_dir, "fakecli", "echo 'please Slow   Down'\nexit 2\n")
    wd4 = tmp_path / "wd4"
    wd4.mkdir()
    text = agent.write_controller(wd4, "p").log_path.read_text()
    assert detect_agent_limit(text) is None  # not a global pattern
    assert detect_agent_limit(text, agent.limit_patterns) is not None


def test_detect_agent_limit_extra_patterns_default_unchanged() -> None:
    assert detect_agent_limit("all fine") is None
    assert detect_agent_limit("HTTP 429") == "429"
    assert detect_agent_limit("zzz", ["zzz"]) is not None


# ------------------------------------------------------------------ parsing

CLAUDE_OUT = json.dumps({"usage": {"input_tokens": 10, "cache_read_input_tokens": 5, "output_tokens": 7}, "total_cost_usd": 0.5})
CODEX_OUT = "\n".join([
    json.dumps({"type": "thread.started", "thread_id": "t"}),
    json.dumps({"type": "turn.completed", "usage": {"input_tokens": 100, "cached_input_tokens": 40, "output_tokens": 20}}),
    "not json",
    json.dumps({"type": "turn.completed", "usage": {"input_tokens": 50, "output_tokens": 5}}),
])
GEMINI_OUT = json.dumps({
    "response": "done",
    "stats": {"models": {"gemini-2.5-pro": {"tokens": {"prompt": 30, "candidates": 4, "total": 34}},
                         "gemini-2.5-flash": {"tokens": {"prompt": 3, "candidates": 1}}}},
})


def test_parse_usage_formats() -> None:
    assert parse_usage("claude-json", CLAUDE_OUT) == (15, 7, 0.5)
    assert parse_usage("codex-jsonl", CODEX_OUT + "\n--- stderr ---\nwarn") == (150, 25, None)
    assert parse_usage("gemini-json", GEMINI_OUT) == (33, 5, None)
    assert parse_usage("none", CLAUDE_OUT) == (None, None, None)
    for fmt in ("claude-json", "codex-jsonl", "gemini-json"):
        assert parse_usage(fmt, "garbage") == (None, None, None)


def test_parse_model() -> None:
    assert parse_model('{"stats": {"model": "gpt-x"}}', model_json_path="stats.model") == "gpt-x"
    assert parse_model("Using model: foo-1 now", model_regex=r"model: (\S+)") == "foo-1"
    assert parse_model("none here", model_regex=r"model: (\S+)") is None
    assert parse_model(GEMINI_OUT, model_regex=r'"models"\s*:\s*\{\s*"([^"]+)"') == "gemini-2.5-pro"


def test_usage_and_model_flow_into_result(env, tmp_path: Path) -> None:
    bin_dir, agents_dir = env
    canned = tmp_path / "canned.json"
    canned.write_text(GEMINI_OUT)
    write_cli(bin_dir, "fakecli", f'cat "{canned}"\n')
    toml_agent(agents_dir, '#TABLES\n[output]\nusage_format = "gemini-json"\nmodel_json_path = "response"\n')
    agent = make("fake")
    res = agent.write_controller(workdir_for(tmp_path), "p")
    assert (res.input_tokens, res.output_tokens, res.cost_usd) == (33, 5, None)
    assert agent.detected_model == "done"


# --------------------------------------------------------------- validation


def bad(extra: str, match: str, command: str = '["fakecli", "{prompt}"]') -> None:
    data_text = (
        'name = "x"\ndescription = "d"\ndocs_url = "https://e.com"\n'
        f"command = {command}\n{extra}"
    )
    import tomllib

    with pytest.raises(AgentConfigError, match=match):
        parse_config(tomllib.loads(data_text))


def test_valid_config_parses() -> None:
    import tomllib

    cfg = parse_config(tomllib.loads(GOOD))
    assert (cfg.name, cfg.binary, cfg.prompt_via) == ("fake", "fakecli", "arg")


def test_validation_errors() -> None:
    bad("bogus = 1\n", "unknown key")
    bad('prompt_via = "carrier-pigeon"\n', "prompt_via")
    bad("", "requires a \\{prompt\\} placeholder", command='["fakecli", "--go"]')
    bad('prompt_via = "stdin"\n', "only valid with", command='["fakecli", "{prompt}"]')
    bad('prompt_via = "file"\n', "prompt_file", command='["fakecli", "x"]')
    bad("", "unknown placeholder", command='["fakecli", "{prompt}", "{nope}"]')
    bad('binary = "other"\n', "must equal command")
    bad('env = ["KEY=secret"]\n', "NAME only")
    bad("timeout = -1\n", "timeout")
    bad("model_args = [\"--m\"]\n", "\\{model\\}")
    bad("\n[jail]\nro_binds = [\"/etc\"]\n", "relative to \\$HOME")
    bad("\n[rate_limit]\npatterns = [\"(\"]\n", "valid regex")
    bad("\n[rate_limit]\nexit_codes = [0]\n", "nonzero")
    bad("\n[output]\nusage_format = \"xml\"\n", "usage_format")
    bad("\n[jail]\nsurprise = []\n", "unknown key")
    import tomllib

    with pytest.raises(AgentConfigError, match="clashes with a built-in"):
        parse_config(tomllib.loads(GOOD.replace('"fake"', '"claude"')))
    with pytest.raises(AgentConfigError, match="missing required key 'docs_url'"):
        parse_config({"name": "x", "description": "d", "command": ["c", "{prompt}"]})


def test_invalid_toml_syntax_and_load_all(env) -> None:
    _, agents_dir = env
    toml_agent(agents_dir)
    (agents_dir / "broken.toml").write_text("name = [")
    (agents_dir / "claude.toml").write_text(GOOD.replace('"fake"', '"claude"'))
    (agents_dir / "zdup.toml").write_text(GOOD)
    (agents_dir / "ignored.toml.disabled").write_text("not toml at all [")
    configs, problems = load_all()
    assert set(configs) == {"fake"}
    assert {p.name for p, _ in problems} == {"broken.toml", "claude.toml", "zdup.toml"}
    with pytest.raises(AgentConfigError, match="invalid TOML"):
        load_config_file(agents_dir / "broken.toml")


# --------------------------------------------------------- dynamic registry


def test_dynamic_names_and_cli_validation(env) -> None:
    _, agents_dir = env
    assert available_agent_names() == ("claude", "agy", "grok", "scripted")
    toml_agent(agents_dir)
    assert available_agent_names() == ("claude", "agy", "grok", "scripted", "fake")
    from robocoder import agents as pkg

    assert "fake" in pkg.AGENT_NAMES
    assert cli._parse_agents("fake,scripted") == "fake,scripted"
    import argparse

    with pytest.raises(argparse.ArgumentTypeError, match="nope"):
        cli._parse_agents("fake,nope")
    with pytest.raises(KeyError, match="unknown agent"):
        make_agent("nope", "default", 1)


def test_shipped_configs_are_valid() -> None:
    repo_agents = Path(__file__).resolve().parents[1] / "agents"
    configs, problems = load_all(repo_agents)
    assert problems == []
    assert {"codex", "gemini", "aider", "cursor"} <= set(configs)
    for cfg in configs.values():
        assert cfg.docs_url.startswith("https://")
    codex = GenericAgent(configs["codex"], "gpt-x", jail="none")
    cmd, stdin = codex.build_command(Path("/w"), "do it")
    assert cmd[:2] == ["codex", "exec"] and cmd[-3:] == ["-m", "gpt-x", "-"] and "--full-auto" not in cmd
    assert stdin == "do it"
    gem, _ = GenericAgent(configs["gemini"], "m", jail="none").build_command(Path("/w"), "P")
    assert gem[:3] == ["gemini", "-p", "P"] and "yolo" in gem
    assert GenericAgent(configs["aider"], jail="none").build_command(Path("/w"), "P")[0][-1] == "controller.py"
    cur, _ = GenericAgent(configs["cursor"], jail="none").build_command(Path("/w"), "P")
    assert cur == ["cursor-agent", "-p", "P", "--force", "--output-format", "text"]


# ------------------------------------------------------------ robocoder agents


def test_agents_command_lists_missing_binary_and_invalid(env, capsys: pytest.CaptureFixture[str]) -> None:
    _, agents_dir = env
    toml_agent(agents_dir)
    (agents_dir / "broken.toml").write_text("name = [")
    assert cli.main(["agents"]) == 0
    out = capsys.readouterr().out
    assert "fake" in out and "MISSING" in out and "scripted" in out
    assert "broken.toml" in out and "INVALID" in out


def test_agents_command_json_with_binary_found(env, capsys: pytest.CaptureFixture[str]) -> None:
    bin_dir, agents_dir = env
    write_cli(bin_dir, "fakecli", "exit 0\n")
    toml_agent(agents_dir)
    toml_agent(agents_dir, command='["nothere", "{prompt}"]', name="ghost")
    assert cli.main(["agents", "--json"]) == 0
    rows = {r["name"]: r for r in json.loads(capsys.readouterr().out)}
    assert rows["fake"]["available"] is True and rows["fake"]["path"] == str(bin_dir / "fakecli")
    assert rows["ghost"]["available"] is False and rows["ghost"]["path"] is None
    assert rows["claude"]["kind"] == "builtin"


# --------------------------------------------------------- end to end (loop)


def test_end_to_end_solves_task(env, tmp_path: Path) -> None:
    bin_dir, agents_dir = env
    ref = get_task("cartpole_balance").reference_path
    write_cli(bin_dir, "fakecli", f'cp "{ref}" controller.py\n')
    toml_agent(agents_dir)
    agent = make("fake")
    run = solve(get_task("cartpole_balance"), agent, 2, tmp_path / "runs", tmp_path / "results", render=False, jail="none")
    assert run.solved and run.attempts_used == 1
    assert (run.agent, run.model) == ("fake", "default")
    assert run.agent_errors == []


def test_end_to_end_rate_limit_is_not_an_attempt(env, tmp_path: Path) -> None:
    bin_dir, agents_dir = env
    write_cli(bin_dir, "fakecli", "echo 'Error: rate limit exceeded' >&2\nexit 1\n")
    toml_agent(agents_dir)
    run = solve(get_task("cartpole_balance"), make("fake"), 3, tmp_path / "runs", tmp_path / "results", render=False, jail="none")
    assert run.stopped_reason == "agent_limit"
    assert run.attempts_used == 0 and run.attempts == []
    assert [e.reason for e in run.agent_errors] == ["agent_limit"]


def test_end_to_end_configured_exit_code_and_pattern(env, tmp_path: Path) -> None:
    bin_dir, agents_dir = env
    toml_agent(agents_dir, "#TABLES\n[rate_limit]\nexit_codes = [75]\npatterns = [\"capacity\\\\s+reached\"]\n")
    write_cli(bin_dir, "fakecli", "exit 75\n")
    run = solve(get_task("cartpole_balance"), make("fake"), 3, tmp_path / "r1", None, render=False, jail="none")
    assert run.stopped_reason == "agent_limit" and run.attempts_used == 0

    # exit 0, no edit, custom pattern only the config knows about
    write_cli(bin_dir, "fakecli", "echo 'Capacity   reached, try later'\n")
    run = solve(get_task("cartpole_balance"), make("fake"), 3, tmp_path / "r2", None, render=False, jail="none")
    assert run.stopped_reason == "agent_limit" and run.attempts_used == 0

    # an ordinary nonzero exit stays a plain agent failure (not a limit)
    write_cli(bin_dir, "fakecli", "exit 9\n")
    run = solve(get_task("cartpole_balance"), make("fake"), 3, tmp_path / "r3", None, render=False, jail="none", max_consecutive_agent_errors=2)
    assert run.stopped_reason == "agent_error"


# ======================================================== review fixes (11)
import shutil
import subprocess
import time

from robocoder.agents.base import run_cli_ex
from robocoder.types import RunResult


def _sh(path: Path, body: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(body)
    path.chmod(0o755)
    return path


def _bwrap_ok() -> bool:
    from robocoder.sandbox import bwrap_available

    return bwrap_available()


needs_bwrap = pytest.mark.skipif(not _bwrap_ok(), reason="bwrap unavailable")


def _solve_once(task_name: str, agent, tmp_path: Path, **kw):
    return solve(get_task(task_name), agent, 3, tmp_path / "runs", None, render=False, jail="none", **kw)


# 1 -- jail installs ----------------------------------------------------------


@needs_bwrap
def test_bwrap_jail_binds_install_roots_of_home_installs(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    edit = "echo 'def control(o,t): return [0.0]' > controller.py"
    # cursor-agent installer layout: ~/.local/bin/x -> ~/.local/share/cursor-agent/versions/V/x, launcher finds bundled node
    v = home / ".local/share/cursor-agent/versions/1"
    _sh(v / "cursor-agent", '#!/bin/bash\nD=$(dirname "$(readlink -f "$0")")\nexec "$D/node" "$@"\n')
    _sh(v / "node", f"#!/bin/bash\n{edit}\necho BUNDLED_NODE\n")
    (home / ".local/bin").mkdir(parents=True)
    (home / ".local/bin/cursor-agent").symlink_to(v / "cursor-agent")
    # nvm layout with an env-shebang interpreter living in the same node prefix
    nv = home / ".nvm/versions/node/v22"
    _sh(nv / "bin/fakenode", "#!/bin/bash\nexec bash \"$@\"\n")
    pkg = nv / "lib/node_modules/gem/dist"
    _sh(pkg / "index.sh", '#!/usr/bin/env fakenode\nsource "$(dirname "$(readlink -f "$0")")/chunk.sh"\n')
    (pkg / "chunk.sh").write_text(f"{edit}; echo CHUNK\n")
    (nv / "bin/gem").symlink_to("../lib/node_modules/gem/dist/index.sh")
    # uv tool venv: shebang is the venv python, which links to the system python
    venv = home / ".local/share/uv/tools/aid"
    py3 = shutil.which("python3")
    assert py3
    subprocess.run([py3, "-m", "venv", "--without-pip", str(venv)], check=True)
    _sh(venv / "bin/aid", f"#!{venv}/bin/python\nopen('controller.py','w').write('def control(o,t): return [0.0]\\n')\nprint('VENV_OK')\n")
    (home / ".local/bin/aid").symlink_to(venv / "bin/aid")
    monkeypatch.setenv("PATH", f"{home}/.local/bin:{nv}/bin:{os.environ['PATH']}")

    for exe, marker in (("cursor-agent", "BUNDLED_NODE"), ("gem", "CHUNK"), ("aid", "VENV_OK")):
        wd = tmp_path / f"wd_{exe}"
        wd.mkdir()
        (wd / "controller.py").write_text("# stub\n")
        run = run_cli_ex([exe], wd, 30, jail="bwrap")
        assert run.ok, (exe, run.output)
        assert marker in run.output
        assert "def control" in (wd / "controller.py").read_text()
    # but not all of $HOME
    (home / "secret.txt").write_text("x")
    wd = tmp_path / "wd_home"
    wd.mkdir()
    _sh(wd / "peek", f"#!/bin/bash\nls -a {home}\n")
    out = run_cli_ex(["./peek"], wd, 30, jail="bwrap").output
    assert "secret.txt" not in out


def test_shipped_configs_bind_known_install_dirs() -> None:
    configs, _ = load_all(Path(__file__).resolve().parents[1] / "agents")
    assert ".local/share/cursor-agent" in configs["cursor"].ro_binds
    assert ".local/share/uv" in configs["aider"].ro_binds
    assert any(b.startswith(".nvm") for b in configs["gemini"].ro_binds)
    assert any(b.startswith(".nvm") for b in configs["codex"].ro_binds)
    for cfg in configs.values():
        assert "." not in cfg.ro_binds + cfg.rw_binds


# 2 -- false-positive rate limits ----------------------------------------------


@pytest.fixture
def shipped(env):
    _, agents_dir = env
    for n in ("codex", "gemini"):
        shutil.copy(Path(__file__).resolve().parents[1] / "agents" / f"{n}.toml", agents_dir)
    return env


def _canned(tmp_path: Path, name: str, text: str) -> Path:
    p = tmp_path / name
    p.write_text(text)
    return p


def test_gemini_token_stats_429_is_not_a_limit(shipped, tmp_path: Path) -> None:
    bin_dir, _ = shipped
    g = {"response": "fine", "stats": {"models": {"m": {"api": {"totalRequests": 3}, "tokens": {"prompt": 429, "candidates": 5, "total": 434, "tool": 429}}}}}
    f = _canned(tmp_path, "g.json", json.dumps(g, indent=2))
    write_cli(bin_dir, "gemini", f'cat {f}\n')
    run = _solve_once("cartpole_balance", make("gemini"), tmp_path, max_consecutive_agent_errors=1)
    assert run.stopped_reason != "agent_limit"


def test_codex_reasoning_text_then_timeout_is_agent_failed(shipped, tmp_path: Path) -> None:
    bin_dir, _ = shipped
    ev = {"type": "item.completed", "item": {"type": "reasoning", "text": "I'll rate limit the cart force"}}
    f = _canned(tmp_path, "c.jsonl", json.dumps(ev) + "\n")
    write_cli(bin_dir, "codex", f"cat >/dev/null; cat {f}; sleep 30\n")
    run = _solve_once("cartpole_balance", make("codex", timeout=1.5), tmp_path, max_consecutive_agent_errors=1)
    assert run.stopped_reason == "agent_error"
    assert [e.reason for e in run.agent_errors] == ["agent_failed"]


def test_codex_tool_output_quota_word_then_crash_is_agent_failed(shipped, tmp_path: Path) -> None:
    bin_dir, _ = shipped
    evs = [
        {"type": "item.completed", "item": {"type": "command_execution", "aggregated_output": "force budget (quota) exceeded", "exit_code": 0}},
        {"type": "error", "message": "stream disconnected before completion"},
    ]
    f = _canned(tmp_path, "c2.jsonl", "\n".join(json.dumps(e) for e in evs) + "\n")
    write_cli(bin_dir, "codex", f"cat >/dev/null; cat {f}; exit 1\n")
    run = _solve_once("cartpole_balance", make("codex"), tmp_path, max_consecutive_agent_errors=1)
    assert [e.reason for e in run.agent_errors] == ["agent_failed"]


def test_codex_error_event_and_turn_failed_are_limits(shipped, tmp_path: Path) -> None:
    bin_dir, _ = shipped
    for i, ev in enumerate((
        {"type": "error", "message": "Rate limit exceeded, retry later"},
        {"type": "turn.failed", "error": {"message": "You exceeded your current quota"}},
    )):
        f = _canned(tmp_path, f"e{i}.jsonl", json.dumps(ev) + "\n")
        write_cli(bin_dir, "codex", f"cat >/dev/null; cat {f}; exit 1\n")
        run = solve(get_task("cartpole_balance"), make("codex"), 3, tmp_path / f"r{i}", None, render=False, jail="none")
        assert run.stopped_reason == "agent_limit", ev


def test_gemini_error_object_and_stderr_are_limits(shipped, tmp_path: Path) -> None:
    bin_dir, _ = shipped
    f = _canned(tmp_path, "ge.json", json.dumps({"error": {"type": "ApiError", "message": "Too Many Requests", "code": 429}}))
    write_cli(bin_dir, "gemini", f"cat {f}; exit 1\n")
    run = solve(get_task("cartpole_balance"), make("gemini"), 3, tmp_path / "r1", None, render=False, jail="none")
    assert run.stopped_reason == "agent_limit"
    write_cli(bin_dir, "gemini", "echo 'Error 429: rate limit hit' >&2; exit 1\n")
    run = solve(get_task("cartpole_balance"), make("gemini"), 3, tmp_path / "r2", None, render=False, jail="none")
    assert run.stopped_reason == "agent_limit"


def test_usage_format_none_scans_only_last_4kb(env, tmp_path: Path) -> None:
    bin_dir, agents_dir = env
    toml_agent(agents_dir)
    write_cli(bin_dir, "fakecli", "echo 'rate limit mentioned early'; head -c 10000 /dev/zero | tr '\\0' x; echo; exit 1\n")
    run = _solve_once("cartpole_balance", make("fake"), tmp_path, max_consecutive_agent_errors=1)
    assert [e.reason for e in run.agent_errors] == ["agent_failed"]
    write_cli(bin_dir, "fakecli", "head -c 10000 /dev/zero | tr '\\0' x; echo; echo 'rate limit now'; exit 1\n")
    run = solve(get_task("cartpole_balance"), make("fake"), 3, tmp_path / "r2", None, render=False, jail="none")
    assert run.stopped_reason == "agent_limit"


# 3 -- stderr kept on timeout ----------------------------------------------------


def test_timeout_keeps_stderr_and_stdout(tmp_path: Path) -> None:
    script = _sh(tmp_path / "s.sh", "#!/bin/bash\necho OUT\necho 'ERR 429 retrying' >&2\nsleep 30\n")
    run = run_cli_ex([str(script)], tmp_path, 1.0, jail="none")
    assert not run.ok and "OUT" in run.output and "ERR 429 retrying" in run.output and "timed out" in run.output


# 4 -- stdin ----------------------------------------------------------------------


def test_no_stdin_text_means_devnull(tmp_path: Path) -> None:
    r, w = os.pipe()
    saved = os.dup(0)
    os.dup2(r, 0)
    try:
        t0 = time.monotonic()
        run = run_cli_ex(["cat"], tmp_path, 10, jail="none")
        assert run.ok and time.monotonic() - t0 < 5
    finally:
        os.dup2(saved, 0)
        os.close(saved)
        os.close(r)
        os.close(w)


# 5 -- model label ------------------------------------------------------------------


def test_default_model_label_is_default_but_command_uses_default_model(env, tmp_path: Path) -> None:
    bin_dir, agents_dir = env
    write_cli(bin_dir, "fakecli", 'echo "$@" > argv.txt\n')
    toml_agent(agents_dir, 'default_model = "vendor-default"', command='["fakecli", "{prompt}", "--m", "{model}"]')
    agent = make("fake")
    assert agent.model == "default"
    wd = workdir_for(tmp_path)
    agent.write_controller(wd, "p")
    assert (wd / "argv.txt").read_text().split() == ["p", "--m", "vendor-default"]
    assert make("fake", "x").model == "x"


# 6 -- reported model persisted ---------------------------------------------------------


def test_reported_model_reaches_saved_result(env, tmp_path: Path) -> None:
    bin_dir, agents_dir = env
    ref = get_task("cartpole_balance").reference_path
    canned = _canned(tmp_path, "m.json", json.dumps({"stats": {"model": "gpt-real"}}))
    write_cli(bin_dir, "fakecli", f'cat "{canned}"; cp "{ref}" controller.py\n')
    toml_agent(agents_dir, '#TABLES\n[output]\nmodel_json_path = "stats.model"\n')
    agent = make("fake")
    res_dir = tmp_path / "results"
    run = solve(get_task("cartpole_balance"), agent, 2, tmp_path / "runs", res_dir, render=False, jail="none")
    assert run.model == "default" and run.reported_model == "gpt-real"
    saved = next(p for p in res_dir.glob("*.json") if p.name != "index.json")
    assert json.loads(saved.read_text())["reported_model"] == "gpt-real"
    assert RunResult.from_json(saved.read_text()).reported_model == "gpt-real"


def test_reported_model_omitted_when_none_and_old_results_load(tmp_path: Path) -> None:
    ref = get_task("cartpole_balance").reference_path
    run = solve(get_task("cartpole_balance"), __import__("robocoder.agents.scripted", fromlist=["x"]).ScriptedAgent(jail="none"), 1, tmp_path / "r", None, render=False, jail="none")
    assert run.reported_model is None
    assert "reported_model" not in json.loads(run.to_json())
    old = json.loads(run.to_json())
    assert RunResult.from_json(json.dumps(old)).reported_model is None


# 7 -- background child holding stdout -----------------------------------------------------


def test_background_child_holding_stdout_is_not_a_timeout(tmp_path: Path) -> None:
    script = _sh(tmp_path / "s.sh", "#!/bin/bash\nsleep 20 &\necho done\nexit 0\n")
    t0 = time.monotonic()
    run = run_cli_ex([str(script)], tmp_path, 3.0, jail="none")
    assert run.ok and run.returncode == 0 and "done" in run.output
    assert time.monotonic() - t0 < 3.0


def test_real_timeout_still_times_out_and_large_output_ok(tmp_path: Path) -> None:
    big = _sh(tmp_path / "b.sh", "#!/bin/bash\nhead -c 500000 /dev/zero | tr '\\0' y\n")
    run = run_cli_ex([str(big)], tmp_path, 10, jail="none")
    assert run.ok and len(run.output) >= 500000
    slow = _sh(tmp_path / "s.sh", "#!/bin/bash\nsleep 30 &\nsleep 30\n")
    run = run_cli_ex([str(slow)], tmp_path, 1.0, jail="none")
    assert not run.ok and run.returncode is None and "timed out" in run.output and run.seconds < 10


# 8 -- non-finite timeouts --------------------------------------------------------------------


@pytest.mark.parametrize("value", ["nan", "inf", "-inf", "0"])
def test_non_finite_or_nonpositive_timeout_rejected(value: str) -> None:
    bad(f"timeout = {value}\n", "timeout")


# 9 -- bind paths --------------------------------------------------------------------------


@pytest.mark.parametrize("p", [".", "", "./", "a/..", "a/../..", "..", "./.", "/abs", "~", "a/../b/../.."])
def test_bad_bind_paths_rejected(p: str) -> None:
    bad(f'\n[jail]\nrw_binds = ["{p}"]\n', "\\[jail\\]")
    bad(f'\n[jail]\nro_binds = ["{p}"]\n', "\\[jail\\]")


def test_good_bind_paths_accepted() -> None:
    import tomllib

    cfg = parse_config(tomllib.loads(GOOD + '\n[jail]\nro_binds = [".nvm", ".local/share/x"]\n'))
    assert cfg.ro_binds == (".nvm", ".local/share/x")


# 10 -- regex hangs ---------------------------------------------------------------------------


def test_nested_quantifier_patterns_rejected() -> None:
    for pat in (r"(\w+\s?)*limit reached$", r"(a+)+$", r"(.*)*x", r"(a|b+)*c"):
        bad("\n[rate_limit]\npatterns = ['''" + pat + "''']\n", "backtrack")
    bad("\n[rate_limit]\npatterns = ['''a*b*c*d''']\n", "unbounded")
    bad("\n[output]\nmodel_regex = '''(\\w+\\s?)*x'''\n", "backtrack")
    import tomllib

    parse_config(tomllib.loads(GOOD + "\n[rate_limit]\npatterns = ['''slow\\s+down''', '''rate.{0,20}limit''']\n"))


def test_detect_limit_is_bounded_on_adversarial_input() -> None:
    log = "word " * 20000 + "!"
    t0 = time.monotonic()
    detect_agent_limit(log, [r"(\w+\s?)*limit reached$"])
    assert time.monotonic() - t0 < 5


# 11 -- gemini binds ----------------------------------------------------------------------------


def test_gemini_binds_only_its_own_files() -> None:
    cfg = load_all(Path(__file__).resolve().parents[1] / "agents")[0]["gemini"]
    assert ".gemini" not in cfg.rw_binds
    assert all(b.startswith(".gemini/") for b in cfg.rw_binds)
    assert not any("antigravity" in b for b in cfg.rw_binds)


# ------------------------------------- real-CLI findings (2026-12-15 adapters lane)


def _shipped() -> dict:
    configs, problems = load_all(Path(__file__).resolve().parents[1] / "agents")
    assert problems == []
    return configs


def test_codex_accepts_codex_api_key_env() -> None:
    # Real `codex exec` said: "Not logged in. Run `codex login` or set CODEX_API_KEY."
    assert "CODEX_API_KEY" in _shipped()["codex"].env


def test_gemini_trusts_the_attempt_workdir() -> None:
    # Real gemini 0.73: "Approval mode overridden to default because the current folder is not trusted"
    # which silently disables yolo in headless runs; --skip-trust is the documented fix.
    cmd, _ = GenericAgent(_shipped()["gemini"], jail="none").build_command(Path("/w"), "P")
    assert "--skip-trust" in cmd and "yolo" in cmd


def test_aider_does_not_phone_home_or_wait_for_update_prompts() -> None:
    cmd, _ = GenericAgent(_shipped()["aider"], jail="none").build_command(Path("/w"), "P")
    assert "--no-check-update" in cmd and "--no-analytics" in cmd


@pytest.mark.parametrize("jail", ["none", "bwrap"])
def test_missing_binary_is_a_failed_call_not_a_crash(tmp_path: Path, jail: str) -> None:
    from robocoder.agents.base import run_cli_ex

    run = run_cli_ex(["definitely-not-installed-cli-xyz", "x"], tmp_path, 5, jail=jail)
    assert run.ok is False and "not found" in run.output


def test_non_executable_file_is_a_failed_call_not_a_crash(tmp_path: Path) -> None:
    from robocoder.agents.base import run_cli_ex

    f = tmp_path / "notexec"
    f.write_text("x")
    f.chmod(0o644)
    run = run_cli_ex([str(f)], tmp_path, 5, jail="none")
    assert run.ok is False


@pytest.mark.parametrize("payload", ['{"stats": "unavailable"}', '{"stats": [1, 2]}', '{"stats": 42}'])
def test_gemini_usage_handles_non_dict_stats(payload: str) -> None:
    from robocoder.agents.generic import parse_usage

    assert parse_usage("gemini-json", payload) == (None, None, None)
