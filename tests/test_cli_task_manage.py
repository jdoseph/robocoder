"""`robocoder spec list` lists saved custom tasks; `spec rename` and `spec delete` change them."""
from __future__ import annotations

import errno
import io
import json
import os
import time
from pathlib import Path

import pytest

from robocoder import cli
from robocoder.customtasks import MAX_NAME_LEN
from tests.test_custom_cli import ARM, cwd, name_of  # noqa: F401  cwd is a fixture

TASK = name_of(ARM)
UNKNOWN = "custom_0123456789ab"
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


def files(reg):
    return sorted(p.name for p in reg.iterdir())


def spec_cmd(capsys, *argv):
    rc = cli.main(["spec", *argv])
    out, err = capsys.readouterr()
    return rc, out, err


def answer(monkeypatch, text, tty=True):
    stdin = io.StringIO(text)
    stdin.isatty = lambda: tty
    monkeypatch.setattr("sys.stdin", stdin)


# --- spec rename

def test_rename_saves_the_cleaned_name_and_leaves_the_spec_alone(reg, task, capsys):
    before = (reg / f"{task}.json").read_bytes()
    assert spec_cmd(capsys, "rename", task, " \u5de6\u3000go ") == (0, f"renamed: \u5de6 go ({task})\n", "")
    assert (reg / f"{task}.name").read_text(encoding="utf-8") == "\u5de6 go"
    assert (reg / f"{task}.json").read_bytes() == before


def test_an_empty_name_removes_the_name(reg, named, capsys):
    assert spec_cmd(capsys, "rename", named, "") == (0, f"name removed: {named}\n", "")
    assert files(reg) == [f"{named}.json"]


@pytest.mark.parametrize("name", ["x" * (MAX_NAME_LEN + 1), "a\nb", "a\u202eb", "\udcff"])
def test_a_bad_name_is_refused_and_the_old_one_stays(reg, named, capsys, name):
    rc, out, err = spec_cmd(capsys, "rename", named, name)
    assert (rc, out) == (2, "")
    assert err == f"not renamed: a name has at most {MAX_NAME_LEN} characters, all of them visible or spaces\n"
    assert (reg / f"{named}.name").read_text() == NAME


def test_a_changed_spec_is_not_renamed(reg, task, capsys):
    (reg / f"{task}.json").write_text(json.dumps({**ARM, "tolerance": 0.05}))
    rc, _, err = spec_cmd(capsys, "rename", task, "New")
    assert rc == 2 and "was modified" in err
    assert files(reg) == [f"{task}.json"]


# --- both

BOTH = pytest.mark.parametrize("argv, prefix", [(("rename", "{}", "New"), "not renamed: "), (("delete", "{}", "--yes"), "not deleted: ")])


def both(capsys, argv, task_id):
    return spec_cmd(capsys, *(a.format(task_id) for a in argv))


@BOTH
@pytest.mark.parametrize("bad", ["arm_reach", "../x", "custom_0123456789AB", f"{UNKNOWN}.json", ""])
def test_a_bad_id_is_refused(reg, task, capsys, argv, prefix, bad):
    rc, out, err = both(capsys, argv, bad)
    assert (rc, out) == (2, "") and err.startswith(prefix) and "is not a custom task id" in err
    assert files(reg) == [f"{task}.json"]


@BOTH
def test_no_such_task_is_reported(cwd, capsys, argv, prefix):  # noqa: F811
    for _ in range(2):  # without the directory, then with it
        rc, out, err = both(capsys, argv, UNKNOWN)
        assert (rc, out) == (2, "") and err.startswith(f"{prefix}no saved custom task {UNKNOWN} in ")
        (cwd / "results" / "custom_specs").mkdir(parents=True, exist_ok=True)
    assert files(cwd / "results" / "custom_specs") == []


@BOTH
def test_a_symlinked_task_is_refused(cwd, reg, task, capsys, argv, prefix):  # noqa: F811
    target = cwd / "target.json"
    (reg / f"{task}.json").rename(target)
    (reg / f"{task}.json").symlink_to(target)
    rc, _, err = both(capsys, argv, task)
    assert rc == 2 and err.startswith(prefix) and "symlink" in err
    assert target.is_file() and files(reg) == [f"{task}.json"]


@BOTH
def test_a_symlinked_registry_is_refused(cwd, reg, named, capsys, argv, prefix):  # noqa: F811
    real = cwd / "real"
    reg.rename(real)
    reg.symlink_to(real)
    rc, _, err = both(capsys, argv, named)
    assert rc == 2 and err.startswith(prefix) and "symlink" in err
    assert files(real) == [f"{named}.json", f"{named}.name"] and (real / f"{named}.name").read_text() == NAME


@BOTH
def test_the_registry_from_the_environment_is_used(cwd, reg, named, capsys, monkeypatch, argv, prefix):  # noqa: F811
    monkeypatch.setenv("ROBOCODER_CUSTOM_SPECS_DIR", str(cwd / "other"))  # `run` and `eval` read this one too
    rc, _, err = both(capsys, argv, named)
    assert rc == 2 and str(cwd / "other") in err
    assert (reg / f"{named}.name").read_text() == NAME


def test_a_symlinked_name_is_replaced_not_followed(cwd, reg, task, capsys):  # noqa: F811
    victim = cwd / "victim"
    victim.write_text("secret")
    (reg / f"{task}.name").symlink_to(victim)
    assert cli._task_label(task) == task
    assert spec_cmd(capsys, "rename", task, "Mine")[0] == 0
    assert victim.read_text() == "secret" and cli._task_label(task) == f"Mine ({task})"


# --- spec delete

def test_delete_with_yes(reg, named, capsys):
    assert spec_cmd(capsys, "delete", named, "--yes") == (0, f"deleted {LABEL}\n", "")
    assert files(reg) == []


@pytest.mark.parametrize("text, deleted", [("y\n", True), ("YES\n", True), ("n\n", False), ("\n", False), ("", False)])
def test_delete_asks_on_a_terminal(reg, named, capsys, monkeypatch, text, deleted):
    answer(monkeypatch, text)
    rc, out, _ = spec_cmd(capsys, "delete", named)
    assert f"Delete {LABEL}?" in out
    assert rc == (0 if deleted else 1) and ("not deleted" in out) is not deleted
    assert files(reg) == ([] if deleted else [f"{named}.json", f"{named}.name"])


def test_delete_without_a_terminal_needs_yes(reg, named, capsys, monkeypatch):
    answer(monkeypatch, "y\n", tty=False)
    rc, out, err = spec_cmd(capsys, "delete", named)
    assert (rc, out) == (1, "") and "--yes" in err
    assert files(reg) == [f"{named}.json", f"{named}.name"]


def test_delete_does_not_ask_about_a_missing_task(reg, capsys, monkeypatch):
    monkeypatch.setattr("builtins.input", lambda *_: pytest.fail("asked"))
    answer(monkeypatch, "y\n")
    assert spec_cmd(capsys, "delete", UNKNOWN)[0] == 2


def test_a_rename_of_a_task_deleted_meanwhile_leaves_no_name(reg, task, capsys, monkeypatch):
    from robocoder import customtasks

    write = customtasks.write_display_name

    def delete_first(dir_fd, name, display):
        monkeypatch.setattr(customtasks, "write_display_name", write)
        customtasks.delete_registered(dir_fd, name)  # does nothing the second time
        write(dir_fd, name, display)

    monkeypatch.setattr(customtasks, "write_display_name", delete_first)
    rc, out, err = spec_cmd(capsys, "rename", task, "Ghost")
    assert (rc, out) == (2, "") and err.startswith(f"not renamed: no saved custom task {task}")
    assert files(reg) == []  # else the task has the name when it is saved again


def test_ctrl_c_at_the_question_deletes_nothing(reg, named, capsys, monkeypatch):
    def interrupt(*_):
        raise KeyboardInterrupt

    answer(monkeypatch, "")
    monkeypatch.setattr("builtins.input", interrupt)
    rc, out, _ = spec_cmd(capsys, "delete", named)
    assert rc == 1 and "not deleted" in out
    assert files(reg) == [f"{named}.json", f"{named}.name"]


# --- spec list

def listed(out):
    return [line.split(maxsplit=4) for line in out.splitlines()[1:]]


def test_list_shows_id_created_robot_and_name(reg, named, capsys):
    from robocoder.customtasks import register_spec
    from robocoder.spec import CustomTaskSpec

    other = {**ARM, "time_limit": 7.0}
    register_spec(CustomTaskSpec.from_json(json.dumps(other)), reg)
    for task_id in (named, name_of(other)):
        os.utime(reg / f"{task_id}.json", (time.mktime((2026, 12, 24, 9, 5, 0, 0, 0, -1)),) * 2)
    (reg / "notes.json").write_text("{}")  # not a task
    rc, out, err = spec_cmd(capsys, "list")
    assert (rc, err) == (0, "")
    assert out.splitlines()[0].split() == ["id", "created", "robot", "name"]
    assert listed(out) == sorted([[named, "2026-12-24", "09:05", "arm_reach", NAME], [name_of(other), "2026-12-24", "09:05", "arm_reach"]])


def test_list_without_tasks(cwd, capsys):  # noqa: F811
    for _ in range(2):  # without the directory, then with it
        assert spec_cmd(capsys, "list") == (0, f"no saved custom tasks in {Path('results/custom_specs')}\n", "")
        (cwd / "results" / "custom_specs").mkdir(parents=True, exist_ok=True)


@pytest.mark.parametrize("kind", ["changed", "not json", "symlink", "fifo"])
def test_list_reports_a_bad_entry_and_shows_the_others(cwd, reg, named, capsys, kind):  # noqa: F811
    bad = reg / f"{UNKNOWN}.json"
    if kind == "symlink":
        bad.symlink_to(reg / f"{named}.json")
    elif kind == "fifo":
        os.mkfifo(bad)
    else:
        bad.write_text(json.dumps(ARM) if kind == "changed" else "{")
    rc, out, err = spec_cmd(capsys, "list")
    assert rc == 1 and [row[0] for row in listed(out)] == [named]
    assert err.startswith(f"not listed: {UNKNOWN}: ") and err.count("\n") == 1
    assert {"changed": "was modified", "not json": "invalid JSON", "symlink": "symlink", "fifo": "not a regular file"}[kind] in err


def test_list_shows_a_task_whose_name_cannot_be_read_without_its_name(reg, named, capsys, monkeypatch):
    from robocoder import customtasks
    from robocoder.spec import CustomTaskSpec

    other = {**ARM, "time_limit": 7.0}
    customtasks.register_spec(CustomTaskSpec.from_json(json.dumps(other)), reg)
    (reg / f"{name_of(other)}.name").write_text("Slow reach")
    read_fd = customtasks._read_fd

    def broken_disk(fd, path, limit):
        if path.name == f"{named}.name":
            raise OSError(errno.EIO, "Input/output error")
        return read_fd(fd, path, limit)

    monkeypatch.setattr(customtasks, "_read_fd", broken_disk)
    rc, out, err = spec_cmd(capsys, "list", "--json")
    assert (rc, err) == (0, "")
    assert {row["id"]: row["name"] for row in json.loads(out)} == {named: None, name_of(other): "Slow reach"}


def test_list_refuses_a_symlinked_registry(cwd, reg, named, capsys):  # noqa: F811
    reg.rename(cwd / "real")
    reg.symlink_to(cwd / "real")
    rc, out, err = spec_cmd(capsys, "list")
    assert (rc, out) == (2, "") and "symlink" in err


def test_list_follows_the_registry_from_the_environment(cwd, reg, named, capsys, monkeypatch):  # noqa: F811
    monkeypatch.setenv("ROBOCODER_CUSTOM_SPECS_DIR", str(cwd / "other"))
    assert spec_cmd(capsys, "list") == (0, f"no saved custom tasks in {cwd / 'other'}\n", "")
    reg.rename(cwd / "other")
    assert NAME in spec_cmd(capsys, "list")[1]


def test_list_shows_a_menagerie_task_whose_robot_is_not_downloaded(cwd, reg, capsys, monkeypatch):  # noqa: F811
    from robocoder import menagerie

    monkeypatch.setenv(menagerie.ROOT_ENV, str(cwd / "none"))
    spec = {"rig": "menagerie:unitree_go2", "goal": "move_to", "target": [1.0, 0.0, 0.3], "tolerance": 0.2, "time_limit": 4.0}
    (reg / f"{name_of(spec)}.json").write_text(json.dumps(spec))
    rc, out, err = spec_cmd(capsys, "list")
    assert (rc, err) == (0, "") and listed(out)[0][3] == "menagerie:unitree_go2"


def test_rename_works_for_menagerie_task_whose_robot_is_not_downloaded(cwd, reg, capsys, monkeypatch):  # noqa: F811
    from robocoder import menagerie, webapi

    monkeypatch.setenv(menagerie.ROOT_ENV, str(cwd / "none"))
    spec = {"rig": "menagerie:unitree_go2", "goal": "stand", "time_limit": 5.0}
    tid = name_of(spec)
    (reg / f"{tid}.json").write_text(json.dumps(spec))

    rc, out, err = spec_cmd(capsys, "rename", tid, "Go2 Stand")
    assert (rc, err) == (0, "") and "Go2 Stand" in out

    status, body = webapi.task_rename_response(cwd, {"task_id": tid, "name": "My Go2"})
    assert (status, body) == (200, {"task_id": tid, "name": "My Go2"})
    assert (reg / f"{tid}.name").read_text(encoding="utf-8") == "My Go2"


def test_list_on_a_terminal_that_cannot_show_the_name(reg, task, monkeypatch):
    (reg / f"{task}.name").write_text("\u5de6 go", encoding="utf-8")
    out = io.TextIOWrapper(io.BytesIO(), encoding="ascii")
    monkeypatch.setattr("sys.stdout", out)
    assert cli.main(["spec", "list"]) == 0
    out.flush()
    assert out.buffer.getvalue().decode().endswith("\\u5de6 go\n")


@pytest.mark.parametrize("written", [1e14, -1e12, 2.0**62])  # tmpfs keeps such file times
def test_list_shows_a_task_whose_file_time_is_out_of_range(reg, named, capsys, monkeypatch, written):
    monkeypatch.setattr("robocoder.customtasks.list_registered", lambda: ([(named, NAME, "arm_reach", written)], []))
    rc, out, err = spec_cmd(capsys, "list")
    assert (rc, err) == (0, "") and listed(out)[0][:3] == [named, "?", "arm_reach"]


def test_list_help_has_the_exit_codes_and_the_json_keys(capsys):
    with pytest.raises(SystemExit):
        cli.main(["spec", "list", "--help"])
    text = " ".join(capsys.readouterr().out.split())
    assert "exit 0 listed, 1 some entries could not be read, 2 failed" in text
    assert "--json" in text and "id, name, robot, created" in text


def test_list_json(reg, named, capsys):
    from robocoder.customtasks import register_spec
    from robocoder.spec import CustomTaskSpec

    other = {**ARM, "time_limit": 7.0}
    register_spec(CustomTaskSpec.from_json(json.dumps(other)), reg)
    for task_id in (named, name_of(other)):
        os.utime(reg / f"{task_id}.json", (1798103100.5,) * 2)
    (reg / f"{UNKNOWN}.json").write_text("{")
    rc, out, err = spec_cmd(capsys, "list", "--json")
    assert rc == 1 and err.startswith(f"not listed: {UNKNOWN}: ")
    rows = json.loads(out)
    assert [list(row) for row in rows] == [["id", "name", "robot", "created"]] * 2
    assert rows == sorted([
        {"id": named, "name": NAME, "robot": "arm_reach", "created": "2026-12-24T09:05:00+00:00"},
        {"id": name_of(other), "name": None, "robot": "arm_reach", "created": "2026-12-24T09:05:00+00:00"},
    ], key=lambda row: row["id"])


def test_list_json_without_tasks_or_with_a_file_time_out_of_range(reg, named, capsys, monkeypatch):
    monkeypatch.setattr("robocoder.customtasks.list_registered", lambda: ([(named, NAME, "arm_reach", 1e14)], []))
    rc, out, err = spec_cmd(capsys, "list", "--json")
    assert (rc, err) == (0, "") and json.loads(out)[0]["created"] is None
    monkeypatch.setattr("robocoder.customtasks.list_registered", lambda: ([], []))
    assert spec_cmd(capsys, "list", "--json") == (0, "[]\n", "")
