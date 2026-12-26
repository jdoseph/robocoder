"""The CLI shows a custom task's saved name beside its id, and keeps the id alone in --json output and result files."""
from __future__ import annotations

import errno
import io
import json
import sys

import pytest

from robocoder import cli, suite
from tests.test_custom_cli import ARM, REF, cwd, name_of, run_spec, spec_file  # noqa: F401  cwd and spec_file are fixtures

TASK = name_of(ARM)
NAME = "Reach 100% left"
LABEL = f"{NAME} ({TASK})"


@pytest.fixture
def reg(cwd):  # noqa: F811
    path = cwd / "results" / "custom_specs"
    path.mkdir(parents=True)
    return path


@pytest.fixture
def task(reg):
    from robocoder.customtasks import register_spec
    from robocoder.spec import CustomTaskSpec

    register_spec(CustomTaskSpec.from_json(json.dumps(ARM)), reg)
    return TASK


@pytest.fixture
def named(reg, task):
    (reg / f"{task}.name").write_text(NAME, encoding="utf-8")
    return task


def test_run_shows_the_name(cwd, spec_file, named, capsys, monkeypatch):  # noqa: F811
    assert run_spec() == 1
    out = capsys.readouterr().out
    assert f"custom task {LABEL} registered in " in out and f"{LABEL} unsolved" in out
    result = next(p for p in (cwd / "results").glob("*.json") if p.name != "index.json")
    assert json.loads(result.read_text())["task"] == named  # files keep the id
    assert NAME not in result.read_text()

    assert run_spec("--resume") == 1
    assert f"{LABEL} unsolved  SKIPPED" in capsys.readouterr().out

    cli.main(["verify", str(result), "--no-replay"])
    assert f"(scripted, {LABEL})" in capsys.readouterr().out
    cli.main(["verify", str(result), "--no-replay", "--json"])
    assert json.loads(capsys.readouterr().out)["task"] == named

    cli.main(["leak-audit", str(result)])
    assert f"scripted on {LABEL} run_id=" in capsys.readouterr().out
    (cwd / "elsewhere").mkdir()
    monkeypatch.chdir(cwd / "elsewhere")  # the name is in the results directory of the file, not in this one
    for argv in (["leak-audit", str(result)], ["verify", str(result), "--no-replay"]):
        cli.main(argv)
        assert LABEL in capsys.readouterr().out, argv
    monkeypatch.chdir(cwd)
    run_dir = next((cwd / "runs").glob(f"*_{named}"))
    cli.main(["leak-audit", str(run_dir)])
    assert f"({LABEL}): " in capsys.readouterr().out
    cli.main(["leak-audit", str(run_dir), "--json"])
    assert json.loads(capsys.readouterr().out)["task"] == named


def test_eval_shows_the_name(cwd, named, capsys):  # noqa: F811
    assert cli.main(["eval", named, str(REF), "--seeds", "0", "--no-render"]) in (0, 1)
    assert capsys.readouterr().out.startswith(f"# {LABEL}: ")
    assert json.loads((cwd / "runs" / f"eval_{named}" / "report.json").read_text())["task"] == named


def test_suite_results_show_the_name(cwd, named, capsys):  # noqa: F811
    (cwd / "s.toml").write_text(f'[[job]]\nagent = "scripted"\ntasks = ["{named}"]\nmax_attempts = 1\n')
    suite.run_suite(cwd / "s.toml")
    assert f"{LABEL} unsolved" in capsys.readouterr().out


def test_suite_errors_and_skips_show_the_name(cwd, named, capsys, monkeypatch):  # noqa: F811
    def toml(agent):
        (cwd / "s.toml").write_text(f'[[job]]\nagent = "{agent}"\ntasks = ["{named}"]\nmax_attempts = 1\n')

    def boom(job):
        raise RuntimeError("boom")

    toml("nope")
    suite.run_suite(cwd / "s.toml")
    assert f"{LABEL} ERROR      " in capsys.readouterr().out
    toml("scripted")
    with monkeypatch.context() as m:
        m.setattr(cli, "_run_trial_job", boom)
        suite.run_suite(cwd / "s.toml")
    assert f"{LABEL} ERROR      RuntimeError: boom" in capsys.readouterr().out
    suite.run_suite(cwd / "s.toml")
    capsys.readouterr()
    suite.run_suite(cwd / "s.toml")
    assert f"{LABEL} unsolved  SKIPPED" in capsys.readouterr().out
    assert all(NAME not in p.read_text() for p in (cwd / "results" / "suites").glob("*.json"))


def test_suite_status_dry_run_and_file_errors_show_the_name(cwd, reg, named, capsys):  # noqa: F811
    (cwd / "s.toml").write_text(f'[[job]]\nagent = "scripted"\ntasks = ["{named}", "arm_reach"]\nmax_attempts = 1\n')

    def lines(*argv):
        assert cli.main(["suite", "s.toml", *argv]) == 0
        return capsys.readouterr().out.splitlines()

    custom, builtin = lines("--status")
    assert custom.startswith(f"scripted/default/{LABEL}/0/a1/") and " pending " in custom
    assert builtin.startswith("scripted/default/arm_reach/0/a1/")
    custom, builtin = lines("--dry-run")
    assert custom.startswith(f"would run  scripted/default/{LABEL}/0/a1/")
    assert builtin.startswith("would run  scripted/default/arm_reach/0/a1/")

    (cwd / "s.toml").write_text(f'[[job]]\nagent = "scripted"\nmodel = "a/{named}/b"\ntasks = ["{named}"]\nmax_attempts = 1\n')
    assert f"/a/{named}/b/{LABEL}/0/a1/" in lines("--status")[0]  # a model id may contain the task id

    (reg / f"{named}.json").write_text("{}")
    assert cli.main(["suite", "s.toml", "--dry-run"]) == 2
    assert f"[[job]] #1: task '{LABEL}': " in capsys.readouterr().err


def test_regrade_shows_the_name(cwd, reg, spec_file, named, capsys, monkeypatch):  # noqa: F811
    run_spec()
    result = next(p for p in (cwd / "results").glob("*.json") if p.name != "index.json")
    (cwd / "elsewhere").mkdir()
    monkeypatch.chdir(cwd / "elsewhere")  # the name is in the results directory, not in this one

    def regrade(*argv):
        capsys.readouterr()
        assert cli.main(["regrade", "--results-dir", str(cwd / "results"), *argv]) == 0
        return capsys.readouterr().out

    assert f"{result.name}  {LABEL}  SKIP (up to date" in regrade()
    assert f"{result.name}  {LABEL}  unsolved -> unsolved" in regrade("--all")
    assert NAME not in result.read_text() and json.loads(result.read_text())["task"] == named
    whole = result.read_text()
    for change, reason in [({"stopped_reason": "x"}, "incomplete: stopped_reason=x"), ({"attempts_used": 0}, "incomplete: zero attempts")]:
        result.write_text(json.dumps({**json.loads(whole), **change}))
        assert f"{result.name}  {LABEL}  SKIP ({reason})" in regrade()
    result.write_text(whole)
    (reg / f"{named}.json").unlink()
    assert f"{result.name}  {LABEL}  SKIP (custom task spec not registered" in regrade()


def test_verify_of_an_outside_submission_shows_the_name(cwd, spec_file, named, capsys):  # noqa: F811
    run_spec()
    result = next(p for p in (cwd / "results").glob("*.json") if p.name != "index.json")
    bundle = cwd / "submissions" / "demo"
    bundle.mkdir(parents=True)
    (bundle / "result.json").write_text(result.read_text())
    capsys.readouterr()
    argv = ["verify", str(bundle), "--submission", "--no-replay", "--verdict-out", str(cwd / "v.json")]
    assert cli.main(argv) == 2
    out = capsys.readouterr().out
    assert f" task={LABEL} agent=" in out
    assert f"  reason [unknown_task]: unknown or non-official task '{LABEL}'; known built-in tasks: " in out
    assert cli.main([*argv, "--json"]) == 2
    for text in (capsys.readouterr().out, (cwd / "v.json").read_text()):
        assert json.loads(text)["task"] == named and NAME not in text
        assert f"unknown or non-official task '{named}'" in text


def test_verify_escapes_control_characters_of_a_result(cwd, spec_file, capsys):  # noqa: F811
    run_spec()
    result = next(p for p in (cwd / "results").glob("*.json") if p.name != "index.json")
    evil = "x\x1b]0;owned\x07\nVERIFIED \x9b2J\u202e\r"
    shown = r"x\x1b]0;owned\x07\nVERIFIED \x9b2J\u202e\r"
    text = json.dumps({**json.loads(result.read_text()), "task": evil, "agent": evil, "run_id": evil})
    result.write_text(text)
    bundle = cwd / "submissions" / "demo"
    bundle.mkdir(parents=True)
    (bundle / "result.json").write_text(text)
    for argv in (["verify", str(result), "--no-replay"], ["verify", str(bundle), "--submission", "--no-replay"]):
        capsys.readouterr()
        assert cli.main(argv) == 2
        out = capsys.readouterr().out
        assert out.splitlines()[0].count(shown) == 3  # run id, agent and task, on one line
        assert all(line.isprintable() for line in out.split("\n"))
        assert cli.main([*argv, "--json"]) == 2
        assert json.loads(capsys.readouterr().out)["task"] == evil


def test_leak_audit_escapes_control_characters_of_a_result(cwd, spec_file, capsys):  # noqa: F811
    run_spec()
    result = next(p for p in (cwd / "results").glob("*.json") if p.name != "index.json")
    evil = "x\x1b]0;owned\x07\nclean \x9b2J\u202e\r"
    shown = r"x\x1b]0;owned\x07\nclean \x9b2J\u202e\r"
    data = {**json.loads(result.read_text()), "agent": evil, "run_id": evil}
    finding = {"category": evil, "access": evil, "source": evil, "line": evil, "evidence": evil}
    data["attempts"][0].update(attempt=evil, leak_audit={"status": "flagged", "findings": [finding]})
    result.write_text(json.dumps(data))
    capsys.readouterr()
    assert cli.main(["leak-audit", str(result)]) == 1
    out = capsys.readouterr().out
    assert out.splitlines()[0].count(shown) == 2  # agent and run id
    assert out.splitlines()[1] == f"attempt {shown}: FLAGGED (1 finding(s))"
    assert out.splitlines()[2].count(shown) == 5
    assert all(line.isprintable() for line in out.split("\n"))
    cli.main(["leak-audit", str(result), "--json"])
    assert json.loads(capsys.readouterr().out)["run_id"] == evil
    result.write_text(json.dumps({**data, evil: 1}))  # the error names the unknown field
    assert cli.main(["leak-audit", str(result)]) == 2
    err = capsys.readouterr().err
    assert shown in err and err.count("\n") == 1 and err.strip("\n").isprintable()


@pytest.mark.parametrize("findings, count, lines", [(2, 2, []), (["odd"], 1, ["  odd"])])
def test_leak_audit_shows_findings_that_are_a_count_or_text(cwd, spec_file, capsys, findings, count, lines):  # noqa: F811
    run_spec()
    result = next(p for p in (cwd / "results").glob("*.json") if p.name != "index.json")
    data = json.loads(result.read_text())
    data["attempts"] = [{**data["attempts"][0], "leak_audit": {"status": "flagged", "findings": findings}}]
    data["agent_errors"] = []
    result.write_text(json.dumps(data))
    capsys.readouterr()
    assert cli.main(["leak-audit", str(result)]) == 1
    assert capsys.readouterr().out.splitlines()[1:] == [f"attempt {data['attempts'][0]['attempt']}: FLAGGED ({count} finding(s))", *lines]


def test_usage_errors_show_the_name(reg, named, capsys):
    for argv in (["reference", "--task", named], ["audit", "--task", named]):
        with pytest.raises(SystemExit):
            cli.main(argv)
        assert f"'{LABEL}' is a custom task" in capsys.readouterr().err
    (reg / f"{named}.json").write_text("{}")
    with pytest.raises(SystemExit):
        cli.main(["run", "--agent", "scripted", "--task", named])
    assert f"unknown task '{LABEL}': " in capsys.readouterr().err


def test_the_id_alone_without_a_usable_name(reg, task):
    assert cli._task_label(task) == task
    (reg / f"{task}.name").write_bytes(b"a\nb")
    assert cli._task_label(task) == task
    (reg / f"{task}.name").unlink()
    (reg / "victim").write_text("secret")
    (reg / f"{task}.name").symlink_to(reg / "victim")
    assert cli._task_label(task) == task
    assert cli._task_label("arm_reach") == "arm_reach"


def test_the_id_alone_when_the_name_cannot_be_read(reg, named, monkeypatch):
    from robocoder import customtasks

    def broken_disk(*a):
        raise OSError(errno.EIO, "Input/output error")

    assert cli._task_label(named) == LABEL
    monkeypatch.setattr(customtasks, "_read_fd", broken_disk)
    assert cli._task_label(named) == named


def test_a_terminal_that_cannot_show_the_name_does_not_stop_the_command(reg, task, monkeypatch):
    (reg / f"{task}.name").write_text("\u5de6 go", encoding="utf-8")
    out = io.TextIOWrapper(io.BytesIO(), encoding="ascii")
    monkeypatch.setattr(sys, "stdout", out)
    print(cli._task_label(task), file=out, flush=True)
    assert out.buffer.getvalue().decode() == f"\\u5de6 go ({task})\n"
