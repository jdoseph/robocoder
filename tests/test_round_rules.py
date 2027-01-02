"""Round rules: 1200 s per agent call and no web. The web tools are off in both CLIs, and a call that still happens flags the row."""
from __future__ import annotations

import dataclasses
import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

from robocoder import webrules
from robocoder.agents import make_agent
from robocoder.agents.claude import claude_web_use
from robocoder.agents.stream import agy_web_use
from robocoder.chain import provenance_payload, result_digest
from robocoder.integrity import is_publishable, row_mode
from robocoder.leaderboard import excluded_note, known_issues_list
from robocoder.loop import solve
from robocoder.provenance import collect_provenance
from robocoder.suite import load_suite, run_suite
from robocoder.tasks import get_task
from robocoder.types import RunResult

USAGE = {"input_tokens": 5, "output_tokens": 6}


def tool(i: int, name: str, state: str = "DONE", conv: str = "c1", **info) -> dict:
    return {"event": "step_update", "step_update": {"conversation_id": conv, "step_index": i, "state": state, "step_type": "tool", "tool_name": name,
                                                    "tool_info": {"name": name, "parameters": {}, **info}}}


DENIED = {"error": {"type": "TOOL_ERROR", "message": "tool call denied by pre-tool hook: no web"}}
RESULT = {"event": "result", "result": {"status": "SUCCESS", "response": "ok", "usage": USAGE}}


def log(*docs: dict) -> str:
    return "".join(json.dumps(d) + "\n" for d in docs)


def claude_doc(**kw) -> str:
    return json.dumps({"type": "result", "is_error": False, "result": "ok", "usage": USAGE, **kw})


def fake(tmp_path: Path, monkeypatch, name: str, output: str, exit_code: int = 0) -> Path:
    """A CLI that saves its arguments and hook files, edits controller.py and prints `output`."""
    d = tmp_path / "bin"
    d.mkdir(exist_ok=True)
    (tmp_path / "out").write_text(output)
    (d / name).write_text(f"""#!/bin/bash
[ "$1" = --version ] && {{ echo 1.6.7; exit 0; }}
[ "$1" = usage ] && exit 0
printf '%s\\n' "$@" > {tmp_path}/argv
cp .agents/hooks.json {tmp_path}/hooks.json 2>/dev/null
echo "# edit" >> controller.py
cat {tmp_path}/out
exit {exit_code}
""")
    (d / name).chmod(0o755)
    monkeypatch.setenv("PATH", f"{d}{os.pathsep}{os.environ['PATH']}")
    return tmp_path


def argv(tmp_path: Path) -> list[str]:
    return (tmp_path / "argv").read_text().splitlines()


def run(tmp_path: Path, name: str, **kw) -> RunResult:
    return solve(get_task("arm_reach"), make_agent(name, "m", 20, jail="none", **kw), 1, tmp_path / "runs", tmp_path / "results", render=False, jail="none")


# ---- the flags

def test_claude_in_a_round_has_no_web_tools(tmp_path, monkeypatch) -> None:
    fake(tmp_path, monkeypatch, "claude", claude_doc())
    work = tmp_path / "w"
    work.mkdir()
    make_agent("claude", "m", 20, jail="none").write_controller(work, "p")
    assert "--disallowedTools" not in argv(tmp_path)
    call = make_agent("claude", "m", 20, jail="none", no_web=True).write_controller(work, "p")
    args = argv(tmp_path)
    assert args[args.index("--disallowedTools") + 1] == "WebSearch,WebFetch"
    assert call.web == {"checked": True, "calls": {}, "refused": {}}


def hook_answer(spec: dict, name: str) -> dict | None:
    import re
    [group] = spec["robocoder-no-web"]["PreToolUse"]
    if not re.fullmatch(group["matcher"], name):
        return None
    [h] = group["hooks"]
    return json.loads(subprocess.run(["sh", "-c", h["command"]], input="{}", capture_output=True, text=True, check=True).stdout)


def test_agy_in_a_round_gets_a_deny_hook_and_deny_rules(tmp_path, monkeypatch) -> None:
    fake(tmp_path, monkeypatch, "agy", log(RESULT))
    work = tmp_path / "w"
    work.mkdir()
    make_agent("agy", "m", 20, jail="none").write_controller(work, "p")
    assert "--settings" not in argv(tmp_path) and not (tmp_path / "hooks.json").exists()
    make_agent("agy", "m", 20, jail="none", no_web=True).write_controller(work, "p")
    args = argv(tmp_path)
    settings = json.loads(args[args.index("--settings") + 1])
    assert settings["permissions"]["deny"] == ["read_url(*)", "execute_url(*)"]
    assert settings["trustedWorkspaces"] == [str(work)]  # hooks of a folder that is not trusted are not loaded
    spec = json.loads((tmp_path / "hooks.json").read_text())
    for name in ("search_web", "read_url_content", "read_url", "open_browser_url", "browser_subagent", "webview_browser", "x:search_web"):
        assert hook_answer(spec, name)["decision"] == "deny", name
    for name in ("read_file", "edit_file", "write_file", "run_command", "manage_task"):
        assert hook_answer(spec, name) is None, name


@pytest.mark.skipif(not shutil.which("bwrap"), reason="needs bwrap")
def test_agy_hook_in_the_jail_is_user_wide_and_read_only(tmp_path, monkeypatch) -> None:
    home = tmp_path / "home"
    (home / ".gemini" / "config").mkdir(parents=True)
    (home / ".gemini" / "config" / "config.json").write_text("{}")
    monkeypatch.setenv("HOME", str(home))
    d = home / "bin"
    d.mkdir()
    (d / "agy").write_text("#!/bin/bash\n[ \"$1\" = --version ] && exit 0\ncp ~/.gemini/config/hooks.json ~/.gemini/config/config.json .\n"
                           "echo '{}' > ~/.gemini/config/hooks.json && touch writable\nls -A .agents > agents.txt 2>/dev/null\nexit 0\n")
    (d / "agy").chmod(0o755)
    monkeypatch.setenv("PATH", f"{d}{os.pathsep}{os.environ['PATH']}")
    work = tmp_path / "w"
    work.mkdir()
    call = make_agent("agy", "m", 20, jail="bwrap", no_web=True).write_controller(work, "p")
    assert call.ok, (work / "agent.log").read_text()
    assert hook_answer(json.loads((work / "hooks.json").read_text()), "search_web")["decision"] == "deny"
    assert (work / "config.json").read_text() == "{}" and not (work / "writable").exists()
    assert not (work / ".agents").exists()
    assert not (home / ".gemini" / "config" / "hooks.json").exists()  # the user's own settings stay as they were


def test_an_agent_whose_web_tools_cannot_be_turned_off_is_refused(tmp_path) -> None:
    with pytest.raises(ValueError, match="web"):
        make_agent("codex", "default", 20, no_web=True)
    f = tmp_path / "s.toml"
    f.write_text('no_web = true\n[[job]]\nagent = "codex"\ntasks = ["arm_reach"]\n')
    with pytest.raises(ValueError, match="web"):
        load_suite(f)
    f.write_text('no_web = "yes"\n[[job]]\nagent = "claude"\ntasks = ["arm_reach"]\n')
    with pytest.raises(ValueError, match="no_web"):
        load_suite(f)


# ---- what a log says

def test_agy_log_shows_web_calls_and_refused_ones() -> None:
    use = agy_web_use(log(tool(1, "read_file"), tool(2, "search_web", "ACTIVE"), tool(2, "search_web", output="hits"), tool(3, "search_web", output="hits"),
                          tool(2, "search_web", conv="c2", output="hits"), tool(4, "read_url_content", **DENIED), RESULT))
    assert use == {"checked": True, "calls": {"search_web": 3}, "refused": {"read_url_content": 1}}


def test_agy_call_cut_off_by_the_time_limit_counts() -> None:
    use = agy_web_use(log(tool(1, "search_web", "ACTIVE")) + "\n--- timed out after 2 s ---")
    assert use == {"checked": True, "calls": {"search_web": 1}, "refused": {}}


@pytest.mark.parametrize("text", ["", "agy: crashed\n", log(RESULT) + "[robocoder: 99 bytes of output skipped]\n",
                                  log({"event": "step_update", "step_update": {"step_index": 1, "state": "DONE", "subagent_info": {"subagents": [{}]}}}, RESULT)])
def test_agy_log_that_cannot_show_every_call_is_not_called_checked(text) -> None:
    assert agy_web_use(text)["checked"] is False


def test_refused_text_in_the_output_of_a_search_does_not_hide_it() -> None:
    assert agy_web_use(log(tool(1, "search_web", output=DENIED["error"]["message"])))["calls"] == {"search_web": 1}


def test_claude_output_shows_web_calls_and_refused_ones() -> None:
    doc = claude_doc(usage={**USAGE, "server_tool_use": {"web_search_requests": 0, "web_fetch_requests": 1}},
                     modelUsage={"a": {"webSearchRequests": 2}, "b": {"webSearchRequests": 1}},
                     permission_denials=[{"tool_name": "WebSearch"}, {"tool_name": "Bash"}])
    assert claude_web_use(doc) == {"checked": True, "calls": {"WebSearch": 3, "WebFetch": 1}, "refused": {"WebSearch": 1}}
    assert claude_web_use("\n--- timed out after 2 s ---") == {"checked": False, "calls": {}, "refused": {}}
    odd = claude_doc(usage=None, modelUsage=[1], permission_denials="x")
    assert claude_web_use(odd) == {"checked": False, "calls": {}, "refused": {}}


# ---- the row

def test_web_call_flags_the_row_and_keeps_it_out_of_the_ranking(tmp_path, monkeypatch) -> None:
    fake(tmp_path, monkeypatch, "agy", log(tool(1, "search_web", output="hits"), tool(2, "search_web", **DENIED), RESULT))
    r = run(tmp_path, "agy", no_web=True)
    assert r.web_audit == {"status": "flagged", "calls": {"search_web": 1}, "refused": {"search_web": 1}, "flagged_calls": [1], "unchecked_calls": []}
    assert r.provenance.timeout_s == 20 and r.provenance.web["mode"] == "blocked"
    [saved] = (tmp_path / "results").glob("*agy*.json")
    back = RunResult.from_json(saved.read_text())
    assert back == r and r.chain["result_sha256"] == result_digest(back)
    assert result_digest(dataclasses.replace(back, web_audit=None)) != result_digest(back)  # the flag cannot be taken off later
    good = dataclasses.replace(back, heldout_mode="salted", provenance=dataclasses.replace(back.provenance, harness_dirty=False, harness_git_sha="a" * 40))
    assert row_mode(good) == "web-flagged" and not is_publishable(good)
    clean = dataclasses.replace(good, web_audit={**good.web_audit, "status": "clean"})
    assert is_publishable(clean) and row_mode(clean) == "eligible"
    assert "1 web-flagged" in excluded_note([good]) and "web-flagged" not in excluded_note([clean])
    assert any("web" in x for x in known_issues_list([good], [good])) and not any("web" in x for x in known_issues_list([clean], [clean]))


def test_failed_calls_are_looked_at_too(tmp_path, monkeypatch) -> None:
    fake(tmp_path, monkeypatch, "agy", log(tool(1, "search_web", output="hits")), exit_code=1)
    r = run(tmp_path, "agy", no_web=True)
    assert r.attempts == [] and r.web_audit["status"] == "flagged" and r.web_audit["flagged_calls"] == list(range(1, len(r.agent_errors) + 1))


def test_runs_outside_a_round_record_the_limit_and_no_web_audit(tmp_path, monkeypatch) -> None:
    fake(tmp_path, monkeypatch, "agy", log(tool(1, "search_web", output="hits"), RESULT))
    r = run(tmp_path, "agy")
    assert r.web_audit is None and "web_audit" not in json.loads(r.to_json())
    assert r.provenance.web is None and r.provenance.timeout_s == 20


def test_rows_from_before_the_rules_keep_their_digest() -> None:
    p = collect_provenance(make_agent("scripted", "default"), 3)
    old = provenance_payload(dataclasses.replace(p, timeout_s=None, web=None))
    assert "timeout_s" not in old and "web" not in old


def test_roll_up() -> None:
    clean, unseen = webrules.web_use({}, {}), webrules.web_use({}, {}, checked=False)
    assert webrules.summarize([clean, unseen])["status"] == "unchecked" and webrules.summarize([clean, unseen])["unchecked_calls"] == [2]
    assert webrules.summarize([clean])["status"] == "clean"


# ---- suite

def test_suite_passes_the_rules_on_and_does_not_reuse_a_row_made_without_them(tmp_path, monkeypatch, capsys) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr("robocoder.loop.git_commit", lambda: "c" * 40)
    fake(tmp_path, monkeypatch, "agy", log(tool(1, "search_web", output="hits"), RESULT))
    job = '[[job]]\nagent = "agy"\nmodel = "m"\ntasks = ["arm_reach"]\n'
    head = 'max_attempts = 1\njail = "none"\n'

    def go(extra: str) -> tuple[int, str]:
        Path("s.toml").write_text(head + extra + job)
        run_suite(Path("s.toml"))
        return len(list(Path("results").glob("*agy*.json"))), capsys.readouterr().out

    assert go("timeout = 20\n")[0] == 1
    n, out = go("timeout = 20\nno_web = true\n")
    assert n == 2 and "WEB-FLAGGED(search_web x1)" in out and "1 web-flagged" in out
    n, out = go("timeout = 20\nno_web = true\n")
    assert n == 2 and "SKIPPED" in out
    assert go("timeout = 30\nno_web = true\n")[0] == 3  # another time limit is another rule


def test_a_suite_without_the_rule_does_not_reuse_a_round_row_and_both_jobs_of_one_suite_run(tmp_path, monkeypatch, capsys) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr("robocoder.loop.git_commit", lambda: "c" * 40)
    fake(tmp_path, monkeypatch, "agy", log(RESULT))
    head = 'max_attempts = 1\njail = "none"\ntimeout = 20\n'
    job = '[[job]]\nagent = "agy"\nmodel = "m"\ntasks = ["arm_reach"]\n'

    def webs() -> list[bool]:
        return sorted(bool(RunResult.from_json(p.read_text()).provenance.web) for p in Path("results").glob("*agy*.json"))

    Path("round.toml").write_text(head + "no_web = true\n" + job)
    run_suite(Path("round.toml"))
    Path("plain.toml").write_text(head + job)
    run_suite(Path("plain.toml"))
    assert webs() == [False, True]
    shutil.rmtree("results")
    Path("both.toml").write_text(head + job + job + "no_web = true\n")
    run_suite(Path("both.toml"))
    assert webs() == [False, True]
    capsys.readouterr()
    run_suite(Path("both.toml"), status=True)
    assert capsys.readouterr().out.count(" complete ") == 2
