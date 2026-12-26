"""POST /api/tasks/rename and /api/tasks/delete: the display name of a saved custom task, and removing the task."""
from __future__ import annotations

import json
import os
import threading

import pytest

from robocoder import webapi
from robocoder.customtasks import MAX_NAME_LEN, load_registered
from robocoder.serve import make_server
from robocoder.tasks import TASKS
from tests.fake_llm import BAD, FakeTransport
from tests.test_serve import BIG, post, req
from tests.test_serve_runs import BODY, mk, start_run  # noqa: F401  mk is a fixture
from tests.test_serve_spec import ARM_GOOD, PUSH_GOOD
from tests.test_serve_spec_approve import approve, body_for, get, saved

RENAME, DELETE = "/api/tasks/rename", "/api/tasks/delete"
UNKNOWN = "custom_0123456789ab"
MISSING = (404, {"error": "no saved custom task has this id"})
BAD_ID = (400, {"error": "task_id must be the id of a saved custom task"})
BAD_NAME = (400, {"error": f"a name has at most {MAX_NAME_LEN} characters, all of them visible or spaces"})


def call(srv, path, body, **kw):
    raw = body if isinstance(body, bytes) else json.dumps(body).encode()
    status, _, out = post(srv, path=path, body=raw, **kw)
    return status, json.loads(out)


def rename(srv, task_id, name, **kw):
    return call(srv, RENAME, {"task_id": task_id, "name": name}, **kw)


def delete(srv, task_id, **kw):
    return call(srv, DELETE, {"task_id": task_id}, **kw)


def row(srv, task_id):
    return next((t for t in get(srv, "/api/tasks")["tasks"] if t["id"] == task_id), None)


@pytest.fixture()
def srv(mk, monkeypatch, tmp_path):
    monkeypatch.setenv("ROBOCODER_CUSTOM_SPECS_DIR", str(tmp_path / "elsewhere"))  # the server must ignore it
    return mk(FakeTransport((BAD,)))


@pytest.fixture()
def reg(srv):
    return srv.root / "results" / "custom_specs"


@pytest.fixture()
def task(srv):
    status, reply = approve(srv, body_for(ARM_GOOD))
    assert status == 200
    return reply["task_id"]


# --- rename

def test_rename_changes_the_shown_name_only(srv, reg, task):
    spec = (reg / f"{task}.json").read_bytes()
    assert row(srv, task)["name"] is None
    assert get(srv, "/api/session")["task_names"] == {}
    assert rename(srv, task, "  Reach <b>left</b> é 机器人 ") == (200, {"task_id": task, "name": "Reach <b>left</b> é 机器人"})
    assert row(srv, task)["name"] == "Reach <b>left</b> é 机器人"
    session = get(srv, "/api/session")
    assert session["task_names"] == {task: "Reach <b>left</b> é 机器人"}
    assert task in session["tasks"]
    assert (reg / f"{task}.json").read_bytes() == spec
    assert saved(srv) == [f"{task}.json", f"{task}.name"]
    assert load_registered(task, reg).name == task  # what the CLI reads
    assert rename(srv, task, "Second") == (200, {"task_id": task, "name": "Second"})
    assert row(srv, task)["name"] == "Second"
    assert approve(srv, body_for(ARM_GOOD))[0] == 200  # saving the same task again keeps its name
    assert row(srv, task)["name"] == "Second"


def test_an_empty_name_takes_the_name_away(srv, task):
    for name in ("", "   "):
        rename(srv, task, "Reach")
        assert rename(srv, task, name) == (200, {"task_id": task, "name": None})
        assert row(srv, task)["name"] is None
        assert saved(srv) == [f"{task}.json"]
    assert rename(srv, task, "") == (200, {"task_id": task, "name": None})  # it has none


@pytest.mark.parametrize("name", [
    "x" * (MAX_NAME_LEN + 1), "a\nb", "a\tb", "a\x00b", "a\x7fb", "a\u202eb", "a\u200bb", "a\u2028b", "\ud800", None, 5, ["x"], {"a": 1}, True,
])
def test_bad_names_are_400_and_keep_the_old_one(srv, task, name):
    assert rename(srv, task, "Old")[0] == 200
    assert rename(srv, task, name) == BAD_NAME
    assert row(srv, task)["name"] == "Old"


def test_the_longest_name_fits(srv, task):
    name = "\U0001f916" * MAX_NAME_LEN  # 4 bytes each
    assert rename(srv, task, name)[0] == 200
    assert row(srv, task)["name"] == name


@pytest.mark.parametrize("content", [b"x" * (MAX_NAME_LEN + 1), b"x" * 5000, b"\xff", b"a\nb", b"a\xe2\x80\xaeb", b""])
def test_a_bad_name_file_is_no_name(srv, reg, task, content):
    (reg / f"{task}.name").write_bytes(content)
    assert row(srv, task)["name"] is None


def test_a_name_file_is_never_read_or_written_through_a_symlink(srv, reg, task, tmp_path):
    victim = tmp_path / "victim"
    victim.write_text("secret")
    link = reg / f"{task}.name"
    link.symlink_to(victim)
    assert row(srv, task)["name"] is None
    assert rename(srv, task, "Mine")[0] == 200  # the link is replaced, not followed
    assert victim.read_text() == "secret"
    assert not link.is_symlink() and link.read_text() == "Mine"


def test_other_spaces_become_plain_ones(srv, task):
    """A Japanese keyboard types U+3000, and copied text often has U+00A0."""
    assert rename(srv, task, "\u3000\u5de6\u3000\u3078\u00a0go\u2003") == (200, {"task_id": task, "name": "\u5de6 \u3078 go"})


def test_a_changed_task_cannot_be_renamed(srv, reg, task):
    path = reg / f"{task}.json"
    path.write_text(path.read_text().replace("0.03", "0.04"))  # its hash is not its name any more
    assert rename(srv, task, "Mine") == MISSING
    assert saved(srv) == [f"{task}.json"]


# --- delete

def test_delete_removes_the_task_and_its_name_and_nothing_else(srv, reg, task):
    other = approve(srv, body_for(PUSH_GOOD))[1]["task_id"]
    rename(srv, task, "Reach")
    rename(srv, other, "Push")
    assert delete(srv, task) == (200, {"task_id": task})
    assert saved(srv) == [f"{other}.json", f"{other}.name"]
    assert get(srv, "/api/session")["tasks"] == [*sorted(TASKS), other]
    assert row(srv, task) is None and row(srv, other)["name"] == "Push"
    assert start_run(srv, body={**BODY, "task_id": task}) == (400, {"error": "unknown task"})
    assert delete(srv, task) == MISSING
    assert approve(srv, body_for(ARM_GOOD))[1]["task_id"] == task  # the same task again: same id, no old name
    assert row(srv, task)["name"] is None


def test_a_task_that_cannot_be_deleted_is_500_with_fixed_text(srv, task, monkeypatch):
    def fail(*a, **kw):
        raise PermissionError(13, "denied", "/secret/path")
    monkeypatch.setattr(os, "unlink", fail)
    assert delete(srv, task) == (500, {"error": "the task could not be deleted from results/custom_specs on the server"})
    assert saved(srv) == [f"{task}.json"]


def test_a_task_that_cannot_be_deleted_keeps_its_name(srv, task, monkeypatch):
    rename(srv, task, "Keep me")
    unlink = os.unlink

    def fail(path, **kw):
        if str(path).endswith(".json"):
            raise PermissionError(13, "denied")
        unlink(path, **kw)
    monkeypatch.setattr(os, "unlink", fail)
    assert delete(srv, task)[0] == 500
    assert row(srv, task)["name"] == "Keep me"


def test_a_name_that_cannot_be_saved_is_500_with_fixed_text(srv, task, monkeypatch):
    def fail(*a, **kw):
        raise PermissionError(13, "denied", "/secret/path")
    monkeypatch.setattr(os, "replace", fail)
    assert rename(srv, task, "x") == (500, {"error": "the name could not be saved in results/custom_specs on the server"})
    assert saved(srv) == [f"{task}.json"]


# --- refused, both endpoints

BOTH = pytest.mark.parametrize("path", [RENAME, DELETE])


def full(path, task_id):
    return {"task_id": task_id, **({"name": "New"} if path == RENAME else {})}


@BOTH
def test_missing_task(srv, path):
    assert call(srv, path, full(path, UNKNOWN)) == MISSING
    assert not (srv.root / "results").exists()


@BOTH
@pytest.mark.parametrize("task_id", [
    "cartpole_balance", "", "custom_", UNKNOWN.upper(), UNKNOWN + "0", UNKNOWN + "\n", UNKNOWN + ".json", "../" + UNKNOWN,
    f"../custom_specs/{UNKNOWN}", "/etc/passwd", "custom_0123456789a/", None, 5, [UNKNOWN],
])
def test_bad_ids(srv, task, path, task_id):
    assert call(srv, path, full(path, task_id)) == BAD_ID
    assert saved(srv) == [f"{task}.json"]


@BOTH
def test_bad_bodies(srv, task, path):
    assert call(srv, path, {}) == (400, {"error": "missing task_id"})
    assert call(srv, path, {**full(path, task), "path": "/etc"}) == (400, {"error": "unknown field"})
    for raw in (b"", b"[]", b"{", b"\xff"):
        assert call(srv, path, raw) == (400, {"error": "bad request"})
    assert call(srv, path, b" " * (BIG + 1)) == (413, {"error": "payload too large"})
    assert post(srv, path=path + "?x=1", body=json.dumps(full(path, task)).encode())[0] == 400
    assert req(srv, "GET", path)[0] == 404
    assert req(srv, "DELETE", path)[0] == 405
    assert saved(srv) == [f"{task}.json"]


def test_rename_needs_a_name_field(srv, task):
    assert call(srv, RENAME, {"task_id": task}) == (400, {"error": "missing name"})


@BOTH
@pytest.mark.parametrize("kw, status", [
    ({"host": "evil.example"}, 403), ({"origin": None}, 403), ({"origin": "http://evil.example"}, 403),
    ({"csrf": None}, 403), ({"csrf": "0" * 64}, 403), ({"ctype": "text/plain"}, 415), ({"ctype": None}, 415),
])
def test_guards(srv, task, path, kw, status):
    assert call(srv, path, full(path, task), **kw)[0] == status
    assert saved(srv) == [f"{task}.json"]


@BOTH
@pytest.mark.parametrize("host", ["127.0.0.1", "0.0.0.0"])
def test_loopback_only(tmp_path, path, host):
    reg = tmp_path / "results" / "custom_specs"
    reg.mkdir(parents=True)
    (reg / f"{UNKNOWN}.json").write_text("{}")
    server = make_server(root=tmp_path, host=host, port=0, allow_non_loopback=True)
    threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True).start()
    try:
        assert call(server, path, full(path, UNKNOWN)) == (403, {"error": "forbidden"})
        assert os.listdir(reg) == [f"{UNKNOWN}.json"]
    finally:
        server.shutdown()
        server.server_close()


@BOTH
def test_a_symlink_or_directory_in_place_of_the_task_is_refused(srv, reg, task, tmp_path, path):
    file = reg / f"{task}.json"
    victim = tmp_path / "victim.json"
    file.rename(victim)  # a valid spec with the right hash, but outside the registry
    file.symlink_to(victim)
    assert call(srv, path, full(path, task)) == MISSING
    assert file.is_symlink() and victim.is_file()
    file.unlink()
    file.mkdir()
    assert call(srv, path, full(path, task)) == MISSING
    assert saved(srv) == [f"{task}.json"]


@BOTH
@pytest.mark.parametrize("link", ["results", "results/custom_specs"])
def test_symlinked_directories_are_refused(srv, task, tmp_path, path, link):
    outside = tmp_path / "outside"
    (srv.root / link).rename(outside)
    (srv.root / link).symlink_to(outside)
    before = sorted(p.name for p in outside.rglob("*"))
    assert call(srv, path, full(path, task)) == MISSING
    assert sorted(p.name for p in outside.rglob("*")) == before


def test_rename_and_delete_wait_for_each_other(srv, task):
    """A rename that lands after a delete would leave a name behind, which the task would get back when saved again."""
    token = get(srv, "/api/session")["csrf"]
    replies = {}
    with webapi._SPEC_CHECK_LOCK:
        threads = [threading.Thread(target=lambda f=f, a=a: replies.update({f: f(srv, *a, csrf=token)[0]}))
                   for f, a in ((delete, (task,)), (rename, (task, "Late")))]
        for t in threads:
            t.start()
        threads[0].join(0.5)
        assert replies == {}
        assert saved(srv) == [f"{task}.json"]
    for t in threads:
        t.join(30)
    assert replies[delete] == 200 and replies[rename] in (200, 404)
    assert saved(srv) == []
