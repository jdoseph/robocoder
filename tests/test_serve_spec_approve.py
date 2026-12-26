"""POST /api/spec/approve (docs/TASKGEN.md section 5): saves a checked custom task, which then can be listed and run."""
from __future__ import annotations

import json
import os
import threading
from concurrent.futures import ThreadPoolExecutor

import pytest

from robocoder import webapi
from robocoder.customtasks import list_registered, load_registered, register_spec
from robocoder.runs import MAX_QUEUE
from robocoder.serve import make_server
from robocoder.spec import CustomTaskSpec, spec_hash
from robocoder.tasks import TASKS
from tests.fake_llm import BAD, FakeTransport
from tests.test_serve import BIG, post, req
from tests.test_serve_runs import BODY, mk, sse, start_run, wait_done  # noqa: F401  mk is a fixture
from tests.test_serve_spec import ARM_GOOD, PUSH_GOOD, RANDOMIZE_GOOD
from tests.test_spec_draft import GO2, robots  # noqa: F401  robots is a fixture

PATH = "/api/spec/approve"
NOT_SAVED = (500, {"error": "the task could not be saved in results/custom_specs on the server"})


def full_hash(spec: dict) -> str:
    return spec_hash(CustomTaskSpec.from_json(json.dumps(spec)))


def body_for(valid: dict, **over) -> dict:
    return {"spec": valid, "confirmed_spec_hash": full_hash(valid), **over}


def approve(srv, body, **kw):
    raw = body if isinstance(body, bytes) else json.dumps(body).encode()
    status, _, out = post(srv, path=PATH, body=raw, **kw)
    return status, json.loads(out)


def get(srv, path):
    status, _, out = req(srv, "GET", path)
    assert status == 200
    return json.loads(out)


def saved(srv) -> list[str]:
    reg = srv.root / "results" / "custom_specs"
    return sorted(os.listdir(reg)) if reg.is_dir() else []


@pytest.fixture()
def srv(mk, monkeypatch, tmp_path):
    monkeypatch.setenv("ROBOCODER_CUSTOM_SPECS_DIR", str(tmp_path / "elsewhere"))  # the server must ignore it
    return mk(FakeTransport((BAD,)))


# --- saved, listed, runnable

@pytest.mark.parametrize("spec", [ARM_GOOD, PUSH_GOOD, RANDOMIZE_GOOD])
def test_approved_task_is_saved_and_listed(srv, spec):
    h = full_hash(spec)
    task_id = f"custom_{h[:12]}"
    assert get(srv, "/api/session")["tasks"] == sorted(TASKS)
    assert approve(srv, body_for(spec)) == (200, {"task_id": task_id, "spec_hash": h})
    assert saved(srv) == [f"{task_id}.json"]
    assert load_registered(task_id, srv.root / "results" / "custom_specs").name == task_id  # what the CLI reads
    assert not (srv.root / "elsewhere").exists()
    assert get(srv, "/api/session")["tasks"] == [*sorted(TASKS), task_id]
    row = get(srv, "/api/tasks")["tasks"][-1]
    assert (row["id"], row["builtin"]) == (task_id, False)


def test_approving_twice_changes_nothing(srv):
    first = approve(srv, body_for(ARM_GOOD))
    path = srv.root / "results" / "custom_specs" / f"{first[1]['task_id']}.json"
    before = path.stat()
    assert approve(srv, body_for(ARM_GOOD)) == first
    assert approve(srv, body_for(ARM_GOOD, spec=json.dumps(ARM_GOOD))) == first  # spec as a JSON string, as in check
    after = path.stat()
    assert (after.st_ino, after.st_mtime_ns) == (before.st_ino, before.st_mtime_ns)
    assert saved(srv) == [path.name]


def test_concurrent_approvals_of_one_spec_save_one_file(srv):
    token = get(srv, "/api/session")["csrf"]
    with ThreadPoolExecutor(6) as pool:
        replies = list(pool.map(lambda _: approve(srv, body_for(PUSH_GOOD), csrf=token), range(6)))
    assert {status for status, _ in replies} == {200}
    assert len(saved(srv)) == 1


def test_approved_task_runs_from_the_web_app(srv):
    _, reply = approve(srv, body_for(PUSH_GOOD))
    task_id = reply["task_id"]
    status, run = start_run(srv, body={**BODY, "task_id": task_id, "max_attempts": 1})
    assert status == 202
    snap = wait_done(srv, run["run_id"])
    assert (snap["status"], snap["error"], snap["task"]) == ("finished", None, task_id)
    assert snap["summary"]["attempts_used"] == 1
    status, run = start_run(srv, body={"agent": "scripted", "tasks": [task_id, "cartpole_balance"]}, key=None)
    assert status == 202
    snap = wait_done(srv, run["run_id"])
    assert snap["status"] == "finished"
    assert [r["task"] for r in snap["summary"]["results"]] == [task_id, "cartpole_balance"]


def test_queued_run_keeps_the_task_it_was_started_with(srv):
    _, reply = approve(srv, body_for(ARM_GOOD))
    gate = threading.Event()
    srv.manager.transport = FakeTransport((BAD,), gate=gate)
    try:
        assert start_run(srv, body={**BODY, "max_attempts": 1})[0] == 202
        status, run = start_run(srv, body={**BODY, "task_id": reply["task_id"], "max_attempts": 1})
        assert status == 202
        (srv.root / "results" / "custom_specs" / f"{reply['task_id']}.json").unlink()
    finally:
        gate.set()
    sse(srv, run["run_id"])  # returns when the run has ended; wait_done only waits for a running one
    snap = wait_done(srv, run["run_id"])
    assert (snap["status"], snap["error"]) == ("finished", None)


def test_unusable_custom_tasks_cannot_run(srv, tmp_path):
    reg = srv.root / "results" / "custom_specs"
    unknown = (400, {"error": "unknown task"})
    assert start_run(srv, body={**BODY, "task_id": "custom_0123456789ab"}) == unknown
    _, reply = approve(srv, body_for(ARM_GOOD))
    path = reg / f"{reply['task_id']}.json"
    text = path.read_text()
    path.write_text(text.replace("0.03", "0.04"))  # its hash is not its name any more
    assert start_run(srv, body={**BODY, "task_id": reply["task_id"]}) == unknown
    outside = tmp_path / "outside.json"
    outside.write_text(text)
    path.unlink()
    path.symlink_to(outside)
    assert start_run(srv, body={**BODY, "task_id": reply["task_id"]}) == unknown
    assert srv.manager.runs == {}


def test_tasks_registered_elsewhere_do_not_run(srv, tmp_path):
    spec = CustomTaskSpec.from_json(json.dumps(ARM_GOOD))
    task, _ = register_spec(spec, tmp_path / "elsewhere")  # ROBOCODER_CUSTOM_SPECS_DIR: not what the page lists
    assert start_run(srv, body={**BODY, "task_id": task.name}) == (400, {"error": "unknown task"})


def test_a_refused_run_does_not_load_its_custom_task(srv, monkeypatch):
    """Loading simulates episodes, so a request that cannot start must not cause it."""
    _, reply = approve(srv, body_for(ARM_GOOD))
    body = {**BODY, "task_id": reply["task_id"]}
    loads = []
    monkeypatch.setattr(webapi, "load_custom_task", lambda *a: loads.append(a))
    assert start_run(srv, body={**body, "trials": 99}) == (400, {"error": "bad trials"})
    assert start_run(srv, body=body, key="") == (400, {"error": "missing or malformed api key"})
    gate = threading.Event()
    srv.manager.transport = FakeTransport((BAD,), gate=gate)
    try:
        for _ in range(1 + MAX_QUEUE):
            assert start_run(srv, body={**BODY, "max_attempts": 1})[0] == 202
        assert start_run(srv, body=body) == (429, {"error": "queue is full"})
    finally:
        for run in srv.manager.runs.values():
            run.cancel.set()
        gate.set()
    assert loads == []


def test_menagerie_task_is_listed_and_runs_only_while_its_robot_is_downloaded(srv, robots, monkeypatch, tmp_path):
    status, reply = approve(srv, body_for(GO2))
    assert status == 200
    task_id = reply["task_id"]
    row = next(t for t in get(srv, "/api/tasks")["tasks"] if t["id"] == task_id)
    task = load_registered(task_id, srv.root / "results" / "custom_specs")
    assert (row["rig"], row["control_hz"], row["action_dim"]) == (GO2["rig"], task.control_hz, task.action_dim)
    status, run = start_run(srv, body={"agent": "scripted", "task_id": task_id}, key=None)
    assert status == 202 and wait_done(srv, run["run_id"])["status"] == "finished"
    monkeypatch.setenv("ROBOCODER_MENAGERIE_ROOT", str(tmp_path / "gone"))
    assert task_id not in get(srv, "/api/session")["tasks"]


def test_the_list_credits_a_menagerie_robot_as_its_card_does_and_no_built_in_rig(srv, robots):
    ids = {spec["rig"]: approve(srv, body_for(spec))[1]["task_id"] for spec in (GO2, ARM_GOOD, PUSH_GOOD)}
    rows = {t["id"]: t for t in get(srv, "/api/tasks")["tasks"]}
    card = next(r for r in get(srv, "/api/menagerie")["robots"] if r["rig"] == GO2["rig"])
    credit = rows[ids[GO2["rig"]]]["robot"]
    assert credit == {k: card[k] for k in ("display_name", "license", "attribution", "license_url")} and all(credit.values())
    assert [t["id"] for t in rows.values() if t.get("robot")] == [ids[GO2["rig"]]]


def test_the_list_is_the_one_of_the_cli_without_the_tasks_whose_robot_is_not_downloaded(srv, robots, monkeypatch, tmp_path):
    ids = {spec["rig"]: approve(srv, body_for(spec))[1]["task_id"] for spec in (GO2, ARM_GOOD, PUSH_GOOD)}
    reg, hidden = srv.root / "results" / "custom_specs", ids[GO2["rig"]]
    (reg / f"{hidden}.name").write_text("Walk")
    (reg / f"{ids['arm_reach']}.name").write_text("Reach high")
    (reg / "custom_000000000000.json").write_text("{bad")
    calls = []
    monkeypatch.setattr(webapi, "list_registered", lambda d, **kw: calls.append(d) or list_registered(d, **kw))

    def shown():
        rows = [t for t in get(srv, "/api/tasks")["tasks"] if not t["builtin"]]
        session = get(srv, "/api/session")
        assert session["tasks"] == [*sorted(TASKS), *(t["id"] for t in rows)]
        assert session["task_names"] == {t["id"]: t["name"] for t in rows if t["name"]}
        return [(t["id"], t["name"], t["rig"]) for t in rows]

    everything = [task[:3] for task in list_registered(reg)[0]]
    assert len(everything) == 3 and shown() == everything
    downloaded = os.environ["ROBOCODER_MENAGERIE_ROOT"]
    monkeypatch.setenv("ROBOCODER_MENAGERIE_ROOT", str(tmp_path / "gone"))
    assert [task[:3] for task in list_registered(reg)[0]] == everything  # it is still saved
    assert shown() == [task for task in everything if task[0] != hidden]
    monkeypatch.setenv("ROBOCODER_MENAGERIE_ROOT", downloaded)
    assert shown() == everything
    assert calls == [reg] * 6


def test_hidden_tasks_do_not_take_the_place_of_others_in_a_long_list(srv, robots, monkeypatch, tmp_path):
    approve(srv, body_for(GO2))
    for i in range(3):
        approve(srv, body_for({**GO2, "time_limit": 5.0 + i}))
        approve(srv, body_for({**ARM_GOOD, "time_limit": 5.0 + i}))
    ids = [task[0] for task in list_registered(srv.root / "results" / "custom_specs")[0] if task[2] == "arm_reach"]
    monkeypatch.setenv("ROBOCODER_MENAGERIE_ROOT", str(tmp_path / "gone"))
    monkeypatch.setattr(webapi, "MAX_CUSTOM_TASKS", 2)
    assert len(ids) == 3
    assert [t["id"] for t in get(srv, "/api/tasks")["tasks"] if not t["builtin"]] == ids[:2]


def test_a_registry_that_cannot_be_read_leaves_the_built_in_tasks(srv, monkeypatch):
    approve(srv, body_for(ARM_GOOD))
    for error in (webapi.CustomTaskError("/secret: a symlink"), PermissionError("/secret")):
        def refuse(d, error=error, **kw):
            raise error
        monkeypatch.setattr(webapi, "list_registered", refuse)
        assert all(t["builtin"] for t in get(srv, "/api/tasks")["tasks"])
        assert get(srv, "/api/session")["tasks"] == sorted(TASKS)


def test_the_list_of_a_root_behind_a_symlink(srv, tmp_path):
    _, reply = approve(srv, body_for(ARM_GOOD))
    link = tmp_path / "link"
    link.symlink_to(srv.root)
    assert webapi.tasks_payload(link)["tasks"][-1]["id"] == reply["task_id"]
    link.unlink()
    link.symlink_to(link)  # a loop
    assert all(t["builtin"] for t in webapi.tasks_payload(link)["tasks"])


# --- refused

@pytest.mark.parametrize("body, error", [
    ({}, "missing spec"), ({"spec": ARM_GOOD}, "missing confirmed_spec_hash"),
    (body_for(ARM_GOOD, path="/etc/passwd"), "unknown field"), (body_for(ARM_GOOD, task_id="x"), "unknown field"),
    *((body_for(ARM_GOOD, confirmed_spec_hash=h), "confirmed_spec_hash must be 64 lowercase hex digits")
      for h in (None, 1, "", full_hash(ARM_GOOD)[:12], full_hash(ARM_GOOD).upper(), "../../x")),
])
def test_bad_bodies_are_400_and_save_nothing(srv, body, error):
    assert approve(srv, body) == (400, {"error": error})
    assert saved(srv) == []


def test_another_hash_than_the_confirmed_one_is_409_and_saves_nothing(srv):
    status, reply = approve(srv, body_for(ARM_GOOD, confirmed_spec_hash=full_hash(PUSH_GOOD)))
    assert status == 409 and "Draft the task again" in reply["error"]
    assert saved(srv) == []


@pytest.mark.parametrize("spec", [
    {**ARM_GOOD, "rig": "nope"}, {**ARM_GOOD, "target": [9.0, 0.0, 0.3]}, {**ARM_GOOD, "extra": 1}, {}, [], None, 5, "x", "/etc/passwd",
    {**ARM_GOOD, "tolerance": float("nan")},
])
def test_invalid_specs_are_400_and_save_nothing(srv, spec):
    status, reply = approve(srv, {"spec": spec, "confirmed_spec_hash": "0" * 64})
    assert status == 400 and reply["error"]
    assert saved(srv) == []


def test_the_zero_action_gate_runs_again(srv, monkeypatch):
    def refuse(spec):
        raise webapi.SpecError("a controller that does nothing passes")
    monkeypatch.setattr(webapi, "validate_gate", refuse)
    assert approve(srv, body_for(ARM_GOOD)) == (400, {"error": "a controller that does nothing passes"})
    assert saved(srv) == []


def test_deeply_nested_spec_is_400(srv):
    raw = b'{"confirmed_spec_hash": "' + b"0" * 64 + b'", "spec": ' + b"[" * 900 + b"]" * 900 + b"}"
    assert approve(srv, raw)[0] == 400


@pytest.mark.parametrize("kw, status", [
    ({"host": "evil.example"}, 403), ({"origin": None}, 403), ({"origin": "http://evil.example"}, 403),
    ({"csrf": None}, 403), ({"csrf": "0" * 64}, 403), ({"ctype": "text/plain"}, 415), ({"ctype": None}, 415),
])
def test_guards(srv, kw, status):
    assert approve(srv, body_for(ARM_GOOD), **kw)[0] == status
    assert saved(srv) == []


def test_guards_on_the_body_and_method(srv):
    assert approve(srv, b" " * (BIG + 1)) == (413, {"error": "payload too large"})
    for raw in (b"", b"[]", b"{", b"\xff"):
        assert approve(srv, raw) == (400, {"error": "bad request"})
    raw = json.dumps(body_for(ARM_GOOD)).encode()
    assert post(srv, path=PATH + "?x=1", body=raw)[0] == 400
    assert req(srv, "GET", PATH)[0] == 404
    assert saved(srv) == []


@pytest.mark.parametrize("host", ["127.0.0.1", "0.0.0.0"])
def test_loopback_only(tmp_path, host):
    (tmp_path / "web").mkdir()
    server = make_server(root=tmp_path, host=host, port=0, allow_non_loopback=True)
    threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True).start()
    try:
        assert approve(server, body_for(ARM_GOOD)) == (403, {"error": "forbidden"})
        assert not (tmp_path / "results").exists()
    finally:
        server.shutdown()
        server.server_close()


# --- safe writes

@pytest.mark.parametrize("link", ["results", "results/custom_specs"])
def test_symlinked_directories_are_refused(srv, tmp_path, link):
    outside = tmp_path / "outside"
    outside.mkdir()
    (srv.root / link).parent.mkdir(exist_ok=True)
    (srv.root / link).symlink_to(outside)
    assert approve(srv, body_for(ARM_GOOD)) == NOT_SAVED
    assert list(outside.iterdir()) == []


def test_a_symlink_in_place_of_the_file_is_refused(srv, tmp_path):
    victim = tmp_path / "victim"
    victim.write_text("keep")
    reg = srv.root / "results" / "custom_specs"
    reg.mkdir(parents=True)
    (reg / f"custom_{full_hash(ARM_GOOD)[:12]}.json").symlink_to(victim)
    assert approve(srv, body_for(ARM_GOOD)) == NOT_SAVED
    assert victim.read_text() == "keep"


def test_a_modified_file_is_put_right(srv):
    _, reply = approve(srv, body_for(ARM_GOOD))
    path = srv.root / "results" / "custom_specs" / f"{reply['task_id']}.json"
    text = path.read_text()
    path.write_text("{bad")
    assert approve(srv, body_for(ARM_GOOD)) == (200, reply)
    assert path.read_text() == text


def test_no_more_tasks_than_the_list_shows(srv, monkeypatch):
    first = approve(srv, body_for(ARM_GOOD))
    monkeypatch.setattr(webapi, "MAX_CUSTOM_TASKS", 1)
    status, reply = approve(srv, body_for(PUSH_GOOD))
    assert (status, reply) == (409, {"error": "results/custom_specs has 1 task files, the most that the web app lists. Delete some first."})
    assert len(saved(srv)) == 1
    assert approve(srv, body_for(ARM_GOOD)) == first  # already saved
