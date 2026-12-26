"""POST /api/submissions/verdicts (docs/SUBMISSIONS.md): publishes a verdicts index for the leaderboard page."""
from __future__ import annotations

import json
import os
import threading
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace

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


def publish(srv, body, mode=None, **kw):
    raw = body if isinstance(body, bytes) else json.dumps(body).encode()
    headers = {} if mode is None else {"X-Publish-Mode": mode}
    status, _, out = post(srv, path=PATH, body=raw, extra=headers, **kw)
    return status, json.loads(out)


def merged(published, added=(), updated=(), unchanged=(), older=(), duplicates=()):
    return 200, {"published": published, "added": list(added), "updated": list(updated), "unchanged": list(unchanged), "older": list(older),
                 "duplicates": list(duplicates)}


def published(srv):
    return load_verdicts_index(folder(srv) / "index.json")


def folder(srv):
    return srv.root / "results" / "verdicts"


def test_the_workflow_index_is_published_as_sent(srv, tmp_path):
    raw = write_verdicts_index([OK, BAD], tmp_path / "artifact.json").read_bytes()
    assert publish(srv, raw) == merged(2, added=["alice_cartpole", "bob_arm"])
    assert os.listdir(folder(srv)) == ["index.json"]  # no temporary file is left
    assert load_verdicts_index(folder(srv) / "index.json") == [OK, BAD]
    status, _, served = req(srv, "GET", "/results/verdicts/index.json")
    assert (status, served) == (200, raw)


def test_publishing_again_merges_by_submission(srv):
    carol = replace(OK, submission="carol_arm", agent="agy")
    assert publish(srv, index(OK, BAD))[0] == 200
    fixed = replace(BAD, status="VERIFIED", reasons=[])
    assert publish(srv, index(carol, fixed, OK)) == merged(3, added=["carol_arm"], updated=["bob_arm"], unchanged=["alice_cartpole"])
    assert published(srv) == [OK, fixed, carol]  # published order first, then the new ones
    assert os.listdir(folder(srv)) == ["index.json"]
    assert publish(srv, index()) == merged(3)
    assert len(published(srv)) == 3


@pytest.mark.parametrize("have, sent, wins", [
    ("2026-12-20T00:00:00Z", "2026-12-21T00:00:00Z", True),
    ("2026-12-21T00:00:00Z", "2026-12-20T00:00:00Z", False),
    ("2026-12-20T09:00:00+09:00", "2026-12-20T00:30:00Z", True),  # compared as times, not as text
    ("2026-12-20T00:00:00Z", "2026-12-20T00:00:00Z", True),
    ("2026-12-21T00:00:00", "2026-12-20T00:00:00Z", False),  # no time zone: UTC
    ("2026-12-21T00:00:00Z", "", True), ("x", "2026-12-20T00:00:00Z", True),  # not comparable: the sent one is the newer one
])
def test_an_older_verdict_does_not_replace_a_newer_one(srv, have, sent, wins):
    old, new = replace(OK, verified_at=have), replace(OK, score=0.5, verified_at=sent)
    assert publish(srv, index(old))[0] == 200
    names = [OK.submission]
    assert publish(srv, index(new)) == (merged(1, updated=names) if wins else merged(1, older=names))
    assert published(srv) == [new if wins else old]


def test_a_submission_twice_in_one_index_is_merged_once(srv):
    assert publish(srv, index(BAD))[0] == 200
    twice = [replace(OK, score=0.1, verified_at="2026-12-21T00:00:00Z"), replace(OK, score=0.2, verified_at="2026-12-20T00:00:00Z")]
    assert publish(srv, index(*twice)) == merged(2, added=["alice_cartpole"])
    assert published(srv) == [BAD, twice[0]]


def test_a_submission_twice_in_the_published_index_is_kept_once_and_reported(srv):
    first, second = replace(OK, score=0.1, verified_at="2026-12-21T00:00:00Z"), replace(OK, score=0.2, verified_at="2026-12-20T00:00:00Z")
    raw = json.dumps(index(first, BAD, second, second)).encode()
    names = [OK.submission]
    for sent, reply, left in [
        ([], merged(2, duplicates=names), [first, BAD]),
        ([replace(BAD, agent="x")], merged(2, updated=["bob_arm"], duplicates=names), [first, replace(BAD, agent="x")]),
        ([OK], merged(2, updated=names, duplicates=names), [OK, BAD]),  # sent as well: both are said
    ]:
        assert publish(srv, raw, mode="replace") == (200, {"published": 4})  # `leaderboard --verdicts` accepts it too
        assert publish(srv, index(*sent)) == reply
        assert published(srv) == left
        assert publish(srv, index(*sent)) == merged(2, unchanged=[v.submission for v in sent])  # said once


def test_replace_mode_replaces_the_index_byte_for_byte(srv):
    assert publish(srv, index(OK, BAD))[0] == 200
    raw = json.dumps(index(BAD)).encode()
    assert publish(srv, raw, mode="replace") == (200, {"published": 1})
    assert (folder(srv) / "index.json").read_bytes() == raw


def test_an_unknown_mode_is_400(srv):
    assert publish(srv, index(OK), mode="append") == (400, {"error": "X-Publish-Mode must be merge or replace"})
    assert not folder(srv).exists()


@pytest.mark.parametrize("content", [b"{", b"\xff", b"", b"{}", json.dumps(index(OK, scope_errors=["x"])).encode(), None])
def test_a_published_index_that_cannot_be_read_is_not_merged_into(srv, content):
    target = folder(srv) / "index.json"
    folder(srv).mkdir()
    if content is None:
        target.mkdir()
    else:
        target.write_bytes(content)
    status, reply = publish(srv, index(BAD))
    assert status == 409 and "published verdicts cannot be read" in reply["error"], reply
    assert str(srv.root) not in reply["error"]
    assert os.listdir(folder(srv)) == ["index.json"]
    if content is not None:
        assert target.read_bytes() == content
        assert publish(srv, index(BAD), mode="replace") == (200, {"published": 1})
        assert published(srv) == [BAD]


def test_a_merge_that_would_be_too_large_is_409_and_writes_nothing(srv, monkeypatch):
    assert publish(srv, index(OK))[0] == 200
    before = (folder(srv) / "index.json").read_bytes()
    monkeypatch.setattr(submissions, "MAX_RESULT_BYTES", len(before) + 50)
    status, reply = publish(srv, index(replace(OK, submission="b")))
    assert status == 409 and "too large" in reply["error"], reply
    assert (folder(srv) / "index.json").read_bytes() == before


def test_merges_at_the_same_time_lose_nothing(srv):
    names = [f"s{i}" for i in range(12)]
    with ThreadPoolExecutor(12) as pool:
        replies = list(pool.map(lambda n: publish(srv, index(replace(OK, submission=n))), names))
    assert [r[0] for r in replies] == [200] * 12
    assert sorted(v.submission for v in published(srv)) == sorted(names)


def test_an_index_larger_than_other_request_bodies_is_accepted(srv):
    many = [SubmissionVerdict(submission=f"s{i}", status="VERIFIED") for i in range(300)]
    body = json.dumps(index(*many)).encode()
    assert len(body) > BIG
    assert publish(srv, body)[1]["published"] == 300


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


def test_a_symlink_in_place_of_the_file_is_not_followed(srv, tmp_path_factory):
    victim = tmp_path_factory.mktemp("outside") / "victim"
    victim.write_text(keep := json.dumps(index(BAD)))
    folder(srv).mkdir()
    (folder(srv) / "index.json").symlink_to(victim)
    assert publish(srv, index(OK))[0] == 409
    assert (folder(srv) / "index.json").is_symlink()
    assert publish(srv, index(OK), mode="replace")[0] == 200
    assert victim.read_text() == keep and not (folder(srv) / "index.json").is_symlink()
    assert published(srv) == [OK]


def test_a_failed_write_is_500_with_fixed_text(srv):
    (folder(srv) / "index.json").mkdir(parents=True)
    assert publish(srv, index(OK), mode="replace") == NOT_SAVED
    assert os.listdir(folder(srv)) == ["index.json"]
