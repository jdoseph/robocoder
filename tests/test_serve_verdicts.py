"""POST /api/submissions/verdicts (docs/SUBMISSIONS.md): publishes a verdicts index for the leaderboard page."""
from __future__ import annotations

import json
import os
import threading

import pytest

from robocoder import submissions
from robocoder.serve import make_server
from robocoder.submissions import RejectionReason, SubmissionVerdict, load_verdicts_index, write_verdicts_index
from tests.test_serve import BIG, post, req, root, srv  # noqa: F401  root and srv are fixtures

PATH = "/api/submissions/verdicts"
OK = SubmissionVerdict(submission="alice_cartpole", status="VERIFIED", agent="claude", score=1.0)
BAD = SubmissionVerdict(submission="bob_arm", status="REJECTED", reasons=[RejectionReason("leak_flag", "attempt 1: é")])
NOT_SAVED = (500, {"error": "the verdicts could not be saved in results/verdicts on the server"})


def index(*verdicts, **over) -> dict:
    return {"schema_version": 1, "submissions": [v.to_dict() for v in verdicts], **over}


def publish(srv, body, **kw):
    raw = body if isinstance(body, bytes) else json.dumps(body).encode()
    status, _, out = post(srv, path=PATH, body=raw, **kw)
    return status, json.loads(out)


def folder(srv):
    return srv.root / "results" / "verdicts"


def test_the_workflow_index_is_published_as_sent(srv, tmp_path):
    raw = write_verdicts_index([OK, BAD], tmp_path / "artifact.json").read_bytes()
    assert publish(srv, raw) == (200, {"published": 2})
    assert os.listdir(folder(srv)) == ["index.json"]  # no temporary file is left
    assert load_verdicts_index(folder(srv) / "index.json") == [OK, BAD]
    status, _, served = req(srv, "GET", "/results/verdicts/index.json")
    assert (status, served) == (200, raw)


def test_publishing_again_replaces_the_index(srv):
    assert publish(srv, index(OK, BAD))[0] == 200
    assert publish(srv, index()) == (200, {"published": 0})
    assert load_verdicts_index(folder(srv) / "index.json") == []


def test_an_index_larger_than_other_request_bodies_is_accepted(srv):
    many = [SubmissionVerdict(submission=f"s{i}", status="VERIFIED") for i in range(300)]
    body = json.dumps(index(*many)).encode()
    assert len(body) > BIG
    assert publish(srv, body) == (200, {"published": 300})


@pytest.mark.parametrize("body, reason", [
    (b"", "not valid JSON"), (b"{", "not valid JSON"), (b"\xff", "not valid JSON"), (b"[" * 100_000, "not valid JSON"),
    (b"[]", "must be a JSON object"), ({}, "schema_version"), (index(OK, schema_version=2), "schema_version"),
    ({"schema_version": 1}, "'submissions' must be a list"), (index(OK, submissions=[1]), "entry 0"),
    (index(OK, submissions=[{**OK.to_dict(), "schema_version": 2}]), "entry 0"),
    (index(OK, submissions=[{**OK.to_dict(), "status": "ok"}]), "status"),
    (index(OK, submissions=[{**OK.to_dict(), "score": float("nan")}]), "not valid JSON"),
    (index(OK, submissions=[{**OK.to_dict(), "score": 10**400}]), "finite number"),
    (index(OK, scope_errors=["submissions/x.txt"]), "scope_errors"),
])
def test_an_invalid_index_is_400_and_keeps_the_published_one(srv, body, reason):
    assert publish(srv, index(OK))[0] == 200
    status, reply = publish(srv, body)
    assert status == 400 and reason in reply["error"], reply
    assert load_verdicts_index(folder(srv) / "index.json") == [OK]


def test_the_error_is_short_and_has_no_key(srv):
    key = "sk-ant-api03-" + "A" * 40
    status, reply = publish(srv, index(submissions=[{**OK.to_dict(), "status": key + "x " * 5000}]))
    assert status == 400 and key not in reply["error"] and len(reply["error"]) <= 300


def test_the_size_cap_is_the_one_of_the_leaderboard(srv, monkeypatch):
    raw = json.dumps(index(OK)).encode()
    monkeypatch.setattr(submissions, "MAX_RESULT_BYTES", len(raw))
    assert publish(srv, raw)[0] == 200
    assert publish(srv, raw + b" ") == (413, {"error": "payload too large"})


@pytest.mark.parametrize("kw, status", [
    ({"host": "evil.example"}, 403), ({"origin": None}, 403), ({"origin": "http://evil.example"}, 403),
    ({"csrf": None}, 403), ({"csrf": "0" * 64}, 403), ({"ctype": "text/plain"}, 415),
])
def test_guards(srv, kw, status):
    assert publish(srv, index(OK), **kw)[0] == status
    assert not folder(srv).exists()


def test_no_query_and_no_get(srv):
    assert post(srv, path=PATH + "?to=../x", body=json.dumps(index(OK)).encode())[0] == 400
    assert req(srv, "GET", PATH)[0] == 404
    assert not folder(srv).exists()


@pytest.mark.parametrize("host", ["127.0.0.1", "0.0.0.0"])
def test_loopback_only(tmp_path, host):
    server = make_server(root=tmp_path, host=host, port=0, allow_non_loopback=True)
    threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True).start()
    try:
        assert publish(server, index(OK)) == (403, {"error": "forbidden"})
        assert not (tmp_path / "results").exists()
    finally:
        server.shutdown()
        server.server_close()


@pytest.mark.parametrize("link", ["results", "results/verdicts"])
def test_symlinked_directories_are_refused(srv, tmp_path_factory, link):
    outside = tmp_path_factory.mktemp("outside")
    if link == "results":
        (srv.root / "results").rename(srv.root / "old")
    (srv.root / link).symlink_to(outside)
    assert publish(srv, index(OK)) == NOT_SAVED
    assert list(outside.iterdir()) == []


def test_a_symlink_in_place_of_the_file_is_replaced_not_followed(srv, tmp_path_factory):
    victim = tmp_path_factory.mktemp("outside") / "victim"
    victim.write_text("keep")
    folder(srv).mkdir()
    (folder(srv) / "index.json").symlink_to(victim)
    assert publish(srv, index(OK))[0] == 200
    assert victim.read_text() == "keep" and not (folder(srv) / "index.json").is_symlink()


def test_a_failed_write_is_500_with_fixed_text(srv):
    (folder(srv) / "index.json").mkdir(parents=True)
    assert publish(srv, index(OK)) == NOT_SAVED
    assert os.listdir(folder(srv)) == ["index.json"]
