"""`robocoder serve --use-env-keys`: the flag, its loopback-only rule, and the audit that a server key never gets out."""
from __future__ import annotations

import json
import threading

import pytest

from robocoder import cli
from robocoder import serve as serve_mod
from robocoder.agents.http_llm import ENDPOINTS
from tests.fake_llm import BAD, REF, FakeTransport
from tests.test_serve import post, req
from tests.test_serve_runs import BODY, sse, start_run, wait_done

KEY = "sk-ant-api03-ENVCANARY0123456789abcdefENVCANARY"
OTHER = "plain.ENVCANARY.no-known-key-prefix"  # only an exact match can redact this one


@pytest.fixture()
def cli_serve(tmp_path, monkeypatch):
    """Runs `robocoder serve ARGS` in a thread through the real CLI, with its own root and a fake provider."""
    monkeypatch.setenv("ANTHROPIC_API_KEY", KEY)
    monkeypatch.setenv("OPENAI_API_KEY", OTHER)
    (tmp_path / "web").mkdir()
    (tmp_path / "web" / "index.html").write_text("<html></html>")
    real, stops = serve_mod.make_server, []

    def start(*args, transport):
        made, up = [], threading.Event()

        def make_server(**kw):
            made.append(real(root=tmp_path, transport=transport, **kw))
            up.set()
            return made[0]
        monkeypatch.setattr(serve_mod, "make_server", make_server)
        t = threading.Thread(target=cli.main, args=(["serve", "--port", "0", *args],), daemon=True)
        t.start()
        assert up.wait(60)
        stops.append((made[0], t))
        return made[0]

    yield start
    for server, t in stops:
        server.shutdown()
        t.join(10)


def test_the_flag_turns_env_keys_on(cli_serve):
    t = FakeTransport()
    srv = cli_serve("--use-env-keys", transport=t)
    data = json.loads(req(srv, "GET", "/api/session")[2])
    assert data["env_keys"] == {p: p in ("anthropic", "openai") for p in ENDPOINTS} and data["capabilities"]["use_env_keys"] is True
    status, d = start_run(srv, key=None)
    assert status == 202 and wait_done(srv, d["run_id"])["summary"]["solved"] is True
    assert {h["x-api-key"] for h in t.seen_headers} == {KEY}


def test_without_the_flag_the_env_is_not_used(cli_serve):
    t = FakeTransport()
    srv = cli_serve(transport=t)
    data = json.loads(req(srv, "GET", "/api/session")[2])
    assert data["env_keys"] == dict.fromkeys(ENDPOINTS, False) and data["capabilities"]["use_env_keys"] is False
    assert start_run(srv, key=None) == (400, {"error": "bad request"})
    assert t.calls == 0


@pytest.mark.parametrize("host", ["127.0.0.1", "0.0.0.0"])
def test_refuses_to_start_with_allow_non_loopback(host, monkeypatch, capsys):
    monkeypatch.setenv("ANTHROPIC_API_KEY", KEY)
    monkeypatch.setattr(serve_mod._Server, "serve_forever", lambda self: pytest.fail("the server started"))
    assert cli.main(["serve", "--port", "0", "--host", host, "--allow-non-loopback", "--use-env-keys"]) == 2
    out = capsys.readouterr()
    assert out.out == "" and "--use-env-keys" in out.err and "--allow-non-loopback" in out.err and "ENVCANARY" not in out.err


@pytest.mark.parametrize("mode", ["ok", "echo_error", "raise"])  # the last two: a provider error that quotes the key
def test_the_key_is_in_no_response_log_or_file(cli_serve, tmp_path, capfd, mode):
    t = FakeTransport(codes=(BAD, REF), mode=mode)
    srv = cli_serve("--use-env-keys", transport=t)
    seen = []

    def get(path):
        status, headers, body = req(srv, "GET", path)
        seen.append(f"{headers} {body.decode()}")
        return status

    for provider in ("anthropic", "openai"):
        status, d = start_run(srv, body={**BODY, "provider": provider}, key=None)
        assert status == 202
        seen.append(json.dumps([d, sse(srv, d["run_id"]), wait_done(srv, d["run_id"])]))
        assert get(f"/api/runs/{d['run_id']}") == 200
    assert KEY in str(t.seen_headers) and OTHER in str(t.seen_headers)  # the canaries were really in use
    for path in ("/api/session", "/api/runs", "/api/agents", "/api/tasks", "/web/index.html"):
        assert get(path) == 200
    assert get("/api/nope") == 404
    for body in ({**BODY, "provider": "nope"}, {**BODY, "model": ""}, {**BODY, "task_id": "nope"}, {**BODY, "x": 1}, {}):
        status, reply = start_run(srv, body=body, key=None)
        assert status == 400
        seen.append(json.dumps(reply))
    status, _, reply = post(srv, path="/api/spec/draft", body=json.dumps({"goal": "reach", "drafter": "anthropic"}).encode())
    assert status == (400 if mode == "ok" else 502)  # the fake provider's reply is no spec; more in test_serve_draft_env_keys.py
    seen.append(reply.decode())
    out = capfd.readouterr()
    assert "POST /api/runs" in out.out + out.err  # the access log was captured
    assert "ENVCANARY" not in "".join(seen) + out.out + out.err
    assert [p for p in tmp_path.rglob("*") if p.is_file() and b"ENVCANARY" in p.read_bytes()] == []
